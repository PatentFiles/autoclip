"""Public YouTube channel lookup, upload pagination and ordered source imports."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx
import yt_dlp
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .. import config, paths
from ..db import connection
from ..pipeline import ffmpeg, ingest
from . import google, studio
from .schemas import SourceOut

router = APIRouter(prefix="/api/channels/profiles/{pid}", tags=["YouTube channels"])
CHANNEL = re.compile(r"UC[A-Za-z0-9_-]{22}")
VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
API = "https://www.googleapis.com/youtube/v3/"
PAGE_SIZE = 40
SCHEMA = (
    "\nCREATE TABLE IF NOT EXISTS youtube_channels (\n profile_id TEXT NOT "
    "NULL REFERENCES studio_profiles(id), channel_id TEXT NOT NULL,\n "
    "title TEXT NOT NULL, uploads TEXT NOT NULL, PRIMARY KEY(profile_id,"
    "channel_id));\nCREATE TABLE IF NOT EXISTS youtube_catalog (\n "
    "profile_id TEXT NOT NULL, video_id TEXT NOT NULL, channel_id TEXT NOT "
    "NULL,\n title TEXT NOT NULL, published TEXT NOT NULL DEFAULT '',\n "
    "PRIMARY KEY(profile_id,video_id));\nCREATE INDEX IF NOT EXISTS "
    "youtube_catalog_channel ON youtube_catalog(profile_id,channel_id,"
    "published);\nCREATE TABLE IF NOT EXISTS youtube_source_items (\n "
    "source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE, "
    "position INTEGER NOT NULL,\n profile_id TEXT NOT NULL, channel_id "
    "TEXT NOT NULL, video_id TEXT NOT NULL, title TEXT NOT NULL,\n PRIMARY "
    "KEY(source_id,position));\nCREATE TABLE IF NOT EXISTS youtube_rules "
    "(\n profile_id TEXT PRIMARY KEY REFERENCES studio_profiles(id), "
    "config TEXT NOT NULL,\n next_scan REAL NOT NULL DEFAULT 0, detail "
    "TEXT NOT NULL DEFAULT '');\nCREATE TABLE IF NOT EXISTS youtube_watch "
    "(\n profile_id TEXT NOT NULL,channel_id TEXT NOT NULL,head TEXT NOT "
    "NULL DEFAULT '',\n back_token TEXT,PRIMARY KEY(profile_id,"
    "channel_id));\nCREATE TABLE IF NOT EXISTS youtube_candidates (\n "
    "profile_id TEXT NOT NULL,video_id TEXT NOT NULL,channel_id TEXT NOT "
    "NULL,published TEXT NOT NULL,\n source_id TEXT,job_id TEXT NOT NULL,"
    "state TEXT NOT NULL DEFAULT 'available',\n claimed_day TEXT NOT NULL "
    "DEFAULT '', detail TEXT NOT NULL DEFAULT '', attempts INTEGER NOT "
    "NULL DEFAULT 0,\n PRIMARY KEY(profile_id,video_id));\nCREATE TABLE IF "
    "NOT EXISTS youtube_slots (\n profile_id TEXT NOT NULL,due TEXT NOT "
    "NULL,clip_id TEXT NOT NULL,export_id TEXT NOT NULL,\n draft TEXT NOT "
    "NULL,state TEXT NOT NULL DEFAULT 'pending',detail TEXT NOT NULL "
    "DEFAULT '',\n PRIMARY KEY(profile_id,due),UNIQUE(profile_id,"
    "clip_id));\n"
)


def init_tables():
    with connection() as db:
        db.executescript(SCHEMA)


class Lookup(BaseModel):
    query: str = Field(min_length=1, max_length=500)


class SaveChannel(BaseModel):
    id: str = Field(pattern="^" + CHANNEL.pattern + "$")


class Selection(BaseModel):
    video_ids: list[str] = Field(min_length=1, max_length=100)
    title: str = Field(default="", max_length=180)


def normalize_input(value):
    text = value.strip()
    if not text:
        raise HTTPException(422, "Enter a channel name, handle, or YouTube channel URL.")
    if re.match(r"^(?:(?:www|m)\.)?youtube\.com/", text, re.I):
        text = "https://" + text
    if "://" in text:
        url = urlsplit(text)
        parts = unquote(url.path).strip("/").split("/")
        if url.scheme not in {"http", "https"} or url.hostname not in {
            "youtube.com",
            "www.youtube.com",
            "m.youtube.com",
        }:
            raise HTTPException(422, "Choose a YouTube channel URL.")
        if parts[-1] in {"videos", "shorts", "streams", "featured", "playlists", "about"}:
            parts.pop()
        if len(parts) == 1 and parts[0].startswith("@"):
            text = parts[0]
        elif len(parts) == 2 and parts[0] == "channel" and CHANNEL.fullmatch(parts[1]):
            text = parts[1]
        elif len(parts) == 2 and parts[0] in {"user", "c"} and re.fullmatch(r"[\w.\-]+", parts[1]):
            return parts[0], parts[1]
        else:
            raise HTTPException(
                422, "Use the channel’s address rather than a video or playlist URL."
            )
    if CHANNEL.fullmatch(text):
        return "id", text
    if text.startswith("@"):
        if not re.fullmatch(r"@[\w.\-·]{2,100}", text):
            raise HTTPException(422, "Enter a valid YouTube channel handle.")
        return "handle", text
    return "name", text


def channel(id_, title, uploads=None):
    if not CHANNEL.fullmatch(id_ or ""):
        return None
    return {
        "id": id_,
        "title": title or id_,
        "uploads": uploads or ("UU" + id_[2:]),
        "url": "https://www.youtube.com/channel/" + id_,
    }


def video(id_, title, published=""):
    if not VIDEO.fullmatch(id_ or ""):
        return None
    return {
        "id": id_,
        "title": title or id_,
        "published": published or "",
        "thumbnail": "https://i.ytimg.com/vi/" + id_ + "/mqdefault.jpg",
    }


@contextmanager
def youtube_client(pid):
    accounts = [a for a in google.list_connections(pid) if a["service"] == "youtube"]
    if not accounts:
        yield None
        return
    _, client = google._authorized(pid, accounts[0]["id"], "youtube")
    with client:
        yield client


def youtube_get(http, resource, **params):
    try:
        response = http.get(API + resource, params=params)
    except httpx.RequestError as exc:
        raise HTTPException(503, "YouTube could not be reached. Try again when online.") from exc
    if not response.is_success:
        if response.status_code in {403, 429}:
            raise HTTPException(
                429,
                "YouTube declined this catalog request. Check the API quota and connected account.",
            )
        raise HTTPException(502, "YouTube could not load this channel catalog.")
    return response.json()


def extract(url, **options):
    try:
        with yt_dlp.YoutubeDL(
            {
                "js_runtimes": {"deno": {}, "node": {}},
                "extract_flat": True,
                "quiet": True,
                "no_warnings": True,
                "socket_timeout": 15,
                "retries": 1,
                **options,
            }
        ) as ydl:
            return ydl.extract_info(url, download=False) or {}
    except yt_dlp.utils.DownloadError as exc:
        raise HTTPException(
            422,
            (
                "YouTube could not read this public page. Check the handle or connect "
                "YouTube in "
                "Profiles."
            ),
        ) from exc


def flat_lookup(kind, value):
    if kind == "name":
        if " " not in value:
            try:
                matches = flat_lookup("handle", "@" + value)
                if matches:
                    return matches
            except HTTPException:
                pass
        from yt_dlp.utils import update_url_query

        url = update_url_query(
            "https://www.youtube.com/results", {"search_query": value, "sp": "EgIQAg=="}
        )
        info = extract(url, playlistend=8)
        choices = []
        for e in info.get("entries") or []:
            if not e:
                continue
            row = channel(e.get("channel_id") or e.get("id"), e.get("channel") or e.get("title"))
            if row and row not in choices:
                choices.append(row)
        return choices
    prefix = {"id": "channel/", "name": "@", "handle": "", "c": "c/", "user": "user/"}[kind]
    info = extract(
        "https://www.youtube.com/" + prefix + quote(value, safe="@") + "/videos", playlistend=1
    )
    row = channel(
        info.get("channel_id") or info.get("id"),
        info.get("channel") or info.get("uploader") or info.get("title"),
    )
    return [row] if row else []


def lookup_channels(pid, value):
    kind, name = normalize_input(value)
    with youtube_client(pid) as http:
        if http is None or kind == "c":
            return flat_lookup(kind, name)
        key = {"id": "id", "handle": "forHandle", "name": "forHandle", "user": "forUsername"}[kind]
        results = []
        if kind != "name" or " " not in name:
            results = youtube_get(
                http, "channels", part="snippet,contentDetails", **{key: name}
            ).get("items", [])
        if not results and kind == "name":
            hits = youtube_get(
                http, "search", part="snippet", type="channel", q=name, maxResults=8
            ).get("items", [])
            return [
                c
                for item in hits
                if (c := channel(item["id"].get("channelId"), item["snippet"]["title"]))
            ]
        return [
            c
            for item in results
            if (
                c := channel(
                    item["id"],
                    item["snippet"]["title"],
                    item["contentDetails"]["relatedPlaylists"]["uploads"],
                )
            )
        ]


@router.post("/lookup")
def lookup(pid: str, body: Lookup):
    studio.ensure_profile(pid)
    return lookup_channels(pid, body.query)


@router.get("/saved")
def saved(pid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        return [
            channel(r["channel_id"], r["title"], r["uploads"])
            for r in db.execute(
                "SELECT * FROM youtube_channels WHERE profile_id=? ORDER BY title COLLATE NOCASE",
                (pid,),
            )
        ]


@router.post("/saved")
def save(pid: str, body: SaveChannel):
    studio.ensure_profile(pid)
    rows = lookup_channels(pid, body.id)
    if not rows:
        raise HTTPException(404, "This YouTube channel could not be found.")
    item = rows[0]
    with connection() as db:
        db.execute(
            """INSERT INTO youtube_channels VALUES(?,?,?,?) ON CONFLICT(profile_id,channel_id)
                   DO UPDATE SET title=excluded.title,uploads=excluded.uploads""",
            (pid, item["id"], item["title"], item["uploads"]),
        )
    return item


@router.delete("/saved/{cid}", status_code=204)
def remove(pid: str, cid: str):
    studio.ensure_profile(pid)
    with connection() as db:
        db.execute("DELETE FROM youtube_channels WHERE profile_id=? AND channel_id=?", (pid, cid))
        db.execute("DELETE FROM youtube_watch WHERE profile_id=? AND channel_id=?", (pid, cid))


def fetch_page(pid, saved_channel, token=""):
    # Tokens are backend-specific. Keeping their origin avoids wrong offsets
    # when a user connects Google later.
    with youtube_client(pid) as http:
        if (http is not None and not token.startswith("flat:")) or token.startswith("api:"):
            if http is None:
                raise HTTPException(409, "The YouTube connection changed. Reload the first page.")
            if token and not token.startswith("api:"):
                raise HTTPException(422, "Invalid video page.")
            params = {"pageToken": token[4:]} if token else {}
            data = youtube_get(
                http,
                "playlistItems",
                part="snippet,contentDetails",
                playlistId=saved_channel["uploads"],
                maxResults=PAGE_SIZE,
                **params,
            )
            entries = []
            for row in data.get("items", []):
                s = row["snippet"]
                details = row.get("contentDetails", {})
                if s.get("title") in {"Private video", "Deleted video"}:
                    continue
                record = video(
                    details.get("videoId"),
                    s["title"],
                    details.get("videoPublishedAt", s.get("publishedAt")),
                )
                if record:
                    entries.append(record)
            nxt = "api:" + data["nextPageToken"] if data.get("nextPageToken") else ""
        else:
            if token and not re.fullmatch(r"flat:[1-9]\d{0,6}", token):
                raise HTTPException(422, "Invalid video page.")
            offset = int(token[5:]) if token else 1
            data = extract(
                "https://www.youtube.com/playlist?list=" + saved_channel["uploads"],
                playliststart=offset,
                playlistend=offset + PAGE_SIZE,
            )
            raw = list(data.get("entries") or [])
            entries = [
                v
                for e in raw[:PAGE_SIZE]
                if e and (v := video(e.get("id"), e.get("title"), e.get("upload_date", "")))
            ]
            nxt = "flat:" + str(offset + PAGE_SIZE) if len(raw) > PAGE_SIZE else ""
    with connection() as db:
        db.executemany(
            """INSERT INTO youtube_catalog VALUES(?,?,?,?,?) ON CONFLICT(profile_id,video_id)
                       DO UPDATE SET title=excluded.title,published=excluded.published""",
            ((pid, i["id"], saved_channel["id"], i["title"], i["published"]) for i in entries),
        )
    return {"items": entries, "next_page_token": nxt}


@router.get("/saved/{cid}/videos")
def list_videos(pid: str, cid: str, page_token: str = ""):
    match = next((c for c in saved(pid) if c["id"] == cid), None)
    if match is None:
        raise HTTPException(404, "Save this channel in the current profile first.")
    return fetch_page(pid, match, page_token)


def join_media(sources, folder):
    """Encode segments sequentially, so 30 phone videos never open 30 decoders at once."""
    w, h = (720, 1280) if sources[0].height > sources[0].width else (1280, 720)
    chunks = []
    for index, source in enumerate(sources):
        part = folder / f"part-{index:03}.mp4"
        args = [ffmpeg.ffmpeg_path(), "-hide_banner", "-loglevel", "error", "-y", "-i", source.path]
        audio = "0:a:0"
        if not source.has_audio:
            args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
            audio = "1:a:0"
        vf = (
            f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,format=yuv420p"
        )
        result = subprocess.run(
            [
                *args,
                "-map",
                "0:v:0",
                "-map",
                audio,
                "-vf",
                vf,
                "-af",
                "aresample=48000,apad",
                "-t",
                str(source.duration_s),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-c:a",
                "aac",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-b:a",
                "160k",
                str(part),
            ],
            capture_output=True,
            timeout=max(300, source.duration_s * 5),
        )
        if result.returncode:
            raise HTTPException(422, f"Could not normalize video {index + 1} for the mashup.")
        chunks.append("file '" + part.name + "'")
    (folder / "parts.txt").write_text("\n".join(chunks), encoding="utf-8")
    out = folder / "mashup.mp4"
    result = subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "1",
            "-i",
            "parts.txt",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(out),
        ],
        cwd=folder,
        capture_output=True,
        timeout=max(300, sum(s.duration_s for s in sources)),
    )
    if result.returncode:
        raise HTTPException(422, "Could not assemble the selected videos.")
    return out


def import_selection(pid, ids, title=""):
    if len(ids) != len(set(ids)):
        raise HTTPException(422, "Choose each source video once.")
    items = []
    with connection() as db:
        for vid in ids:
            row = db.execute(
                (
                    "SELECT v.* FROM youtube_catalog v JOIN youtube_channels c "
                    "USING(profile_id,channel_id) WHERE v.profile_id=? AND "
                    "v.video_id=?"
                ),
                (pid, vid),
            ).fetchone()
            if not row:
                raise HTTPException(404, "A selected video is no longer in a saved channel.")
            items.append(dict(row))
    originals = []
    final = None
    stored = False
    try:
        settings = config.load().ingest
        for item in items:
            src = ingest.ingest_youtube(
                "https://www.youtube.com/watch?v=" + item["video_id"],
                settings,
                allow_silent_video=True,
            )
            originals.append(src)
            if not src.has_video:
                raise HTTPException(422, "Select videos with picture for this project.")
        if len(items) == 1:
            final = originals[0]
        else:
            with tempfile.TemporaryDirectory(prefix="autoclip-mashup-") as temp:
                media = join_media(originals, Path(temp))
                final = ingest.ingest_file(
                    media,
                    move=True,
                    title=title or f"{originals[0].title} + {len(items) - 1} videos",
                )
        with connection() as db:
            db.execute(
                (
                    "INSERT INTO sources(id,type,url,filename,path,title,channel,"
                    "duration_s,width,height,fps,has_audio,has_video,created_at)\n         "
                    "              VALUES(:id,:type,:url,:filename,:path,:title,:channel,"
                    ":duration_s,:width,:height,:fps,:has_audio,:has_video,"
                    ":created_at)"
                ),
                asdict(final),
            )
            db.executemany(
                "INSERT INTO youtube_source_items VALUES(?,?,?,?,?,?)",
                (
                    (final.id, n, pid, i["channel_id"], i["video_id"], i["title"])
                    for n, i in enumerate(items)
                ),
            )
        stored = True
        return final
    except ingest.IngestError as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        for src in originals:
            if not stored or src is not final:
                shutil.rmtree(paths.source_media_dir(src.id), ignore_errors=True)
        if final and final not in originals and not stored:
            shutil.rmtree(paths.source_media_dir(final.id), ignore_errors=True)


@router.post("/import", response_model=SourceOut, status_code=201)
def import_videos(pid: str, body: Selection):
    studio.ensure_profile(pid)
    return SourceOut.of(import_selection(pid, body.video_ids, body.title))
