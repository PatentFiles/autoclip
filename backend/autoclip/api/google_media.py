"""Drive and YouTube media transfers for a single, explicitly chosen Google account."""

from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

API = "https://www.googleapis.com"
YOUTUBE = "https://youtube.googleapis.com"
CHUNK = 8 * 1024 * 1024
DRIVE_ID = re.compile(r"[\w-]{1,200}", re.ASCII)
VIDEO_FIELDS = "id,name,mimeType,size,modifiedTime,videoMediaMetadata(durationMillis)"
PICK_PAGE = 32


def http_client(access_token):
    return httpx.Client(
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=httpx.Timeout(90, connect=15),
        follow_redirects=False,
    )


def _error_reason(response):
    # Return a provider reason (quota, disabled API, unverified client, etc.), never bodies/URLs
    # containing credentials or resumable-session identifiers.
    try:
        error = response.json()["error"]
        reason = (error.get("errors") or [{}])[0].get("reason") or error.get("status", "")
        reason = re.sub(r"[^\w -]", "", str(reason))[:64]
    except (ValueError, TypeError, KeyError, AttributeError):
        reason = ""
    return reason


def _check(response):
    if response.is_success:
        return
    reason = _error_reason(response)
    code = response.status_code
    raise HTTPException(
        code if 400 <= code < 500 else 502, f"Google API returned {code} {reason}.".strip()
    )


def identity(http, service):
    if service == "drive":
        response = http.get(
            API + "/drive/v3/about",
            params={"fields": "user(permissionId,displayName,emailAddress)"},
        )
        _check(response)
        user = response.json()["user"]
        if not user.get("permissionId"):
            raise HTTPException(422, "Google Drive did not identify the signed-in account.")
        return user["permissionId"], user.get("emailAddress") or user.get(
            "displayName"
        ) or "Drive account"
    response = http.get(
        YOUTUBE + "/youtube/v3/channels",
        params={"part": "snippet", "mine": "true", "fields": "items(id,snippet/title)"},
    )
    _check(response)
    channels = response.json().get("items", [])
    if len(channels) != 1:
        raise HTTPException(
            409, "Sign in with the specific YouTube channel or Brand Account to upload to."
        )
    return channels[0]["id"], channels[0]["snippet"]["title"]


def drive_files(http, page_token=""):
    params = {
        "q": "trashed = false and mimeType contains 'video/'",
        "orderBy": "modifiedTime desc",
        "pageSize": 100,
        "includeItemsFromAllDrives": "true",
        "supportsAllDrives": "true",
        "fields": f"nextPageToken,files({VIDEO_FIELDS})",
    }
    if page_token:
        params["pageToken"] = page_token
    response = http.get(API + "/drive/v3/files", params=params)
    _check(response)
    result = response.json()
    return {"files": result.get("files", []), "next_page_token": result.get("nextPageToken")}


def drive_library(http, selections, page_token):
    """Show explicit picks first, followed by the other videos shared with this app.

    Older AutoClip versions discarded Picker IDs. Drive's live list restores their
    accessible videos. For a fresh grant Drive may support files.get before the
    file appears in files.list. In that case resolve the picked ID directly.
    """
    picked_ids = {file_id for _, file_id in selections}
    before = None
    remote_token = ""
    if page_token.startswith("picks:"):
        value = page_token.removeprefix("picks:")
        if not value.isascii() or not value.isdecimal() or len(value) > 19:
            raise HTTPException(422, "Invalid Drive library page.")
        before = int(value)
    else:
        # Accept provider tokens returned by earlier versions as well.
        remote_token = page_token.removeprefix("remote:")

    remote = drive_files(http, remote_token)
    videos = remote["files"]
    files = []
    if selections and (not page_token or before is not None):
        pending = [(seq, key) for seq, key in selections if before is None or seq < before]
        by_id = {item["id"]: item for item in videos}
        for _, key in pending[:PICK_PAGE]:
            item = by_id.get(key)
            if not item:
                response = http.get(
                    f"{API}/drive/v3/files/{key}",
                    params={"fields": VIDEO_FIELDS + ",trashed", "supportsAllDrives": "true"},
                )
                if response.status_code == 404 or (
                    response.status_code == 403
                    and _error_reason(response) == "insufficientFilePermissions"
                ):
                    continue  # Deleted or no longer shared with this client.
                _check(response)
                item = response.json()
            if not item.get("trashed") and item.get("mimeType", "").startswith("video/"):
                files.append({**item, "picked": True})
        if len(pending) > PICK_PAGE:
            return {"files": files, "next_page_token": f"picks:{pending[PICK_PAGE - 1][0]}"}

    files.extend(item for item in videos if item["id"] not in picked_ids)
    token = remote["next_page_token"]
    return {"files": files, "next_page_token": f"remote:{token}" if token else None}


def import_file(http, file_id):
    from ..db import store
    from ..pipeline import ingest
    from .schemas import SourceOut

    if not DRIVE_ID.fullmatch(file_id):
        raise HTTPException(422, "Invalid Drive file ID.")
    url = API + "/drive/v3/files/" + file_id
    details = http.get(url, params={"fields": "name,mimeType,size", "supportsAllDrives": "true"})
    _check(details)
    meta = details.json()
    name = Path(meta["name"]).name
    suffix = Path(name).suffix.lower()
    if suffix not in ingest.ACCEPTED_SUFFIXES or not meta.get("mimeType", "").startswith("video/"):
        raise HTTPException(415, "Select a video format AutoClip can import.")
    with tempfile.TemporaryDirectory(prefix="autoclip-drive-") as temp:
        path = Path(temp) / ("source" + suffix)
        with http.stream(
            "GET", url, params={"alt": "media", "supportsAllDrives": "true"}
        ) as download:
            if not download.is_success:
                download.read()
                _check(download)
            with path.open("wb") as target:
                for chunk in download.iter_bytes(1024 * 1024):
                    target.write(chunk)
        if "size" in meta and path.stat().st_size != int(meta["size"]):
            raise HTTPException(502, "The Drive download was incomplete. Import the file again.")
        try:
            source = ingest.ingest_file(path, move=True, title=Path(name).stem)
        except ingest.IngestError as exc:
            raise HTTPException(422, str(exc)) from exc
    source.filename = name  # Keep the Drive filename for the project; the local path is generated.
    store.create_source(source)
    return SourceOut.of(source)


def _location(response):
    url = response.headers.get("Location", "")
    dest = urlsplit(url)
    if (
        dest.scheme != "https"
        or not (dest.hostname or "").endswith(".googleapis.com")
        or dest.username
        or dest.password
        or dest.port not in (None, 443)
    ):
        raise HTTPException(502, "Google returned an invalid upload-session address.")
    return url


def _next_offset(response):
    received = response.headers.get("Range")
    if received is None:
        return 0
    match = re.fullmatch(r"bytes=0-(\d+)", received)
    if not match:
        raise HTTPException(502, "Google returned an invalid upload offset.")
    return int(match.group(1)) + 1


def _upload(http, endpoint, params, body, media):
    """Retry only the SAME session. A lost final response must never start a second video."""
    total = media.stat().st_size
    if total == 0:
        raise HTTPException(422, "Cannot upload an empty video.")
    start = http.post(
        endpoint,
        params={**params, "uploadType": "resumable"},
        json=body,
        headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(total)},
    )
    _check(start)
    url = _location(start)
    offset, failures, probe = 0, 0, False
    with media.open("rb") as stream:
        while failures <= 4:
            if probe:
                content, span = b"", f"bytes */{total}"
            else:
                stream.seek(offset)
                content = stream.read(CHUNK)
                if not content:
                    raise HTTPException(
                        409,
                        "The clip changed during upload. Verify the destination before retrying.",
                    )
                span = f"bytes {offset}-{offset + len(content) - 1}/{total}"
            try:
                reply = http.put(
                    url,
                    headers={"Content-Type": "video/mp4", "Content-Range": span},
                    content=content,
                )
            except httpx.TransportError:
                reply = None
            if reply is None or reply.status_code in {429, 500, 502, 503, 504}:
                failures += 1
                probe = True
                if failures <= 4:
                    time.sleep(2 ** (failures - 1))
                continue
            if reply.status_code == 308:
                acknowledged = _next_offset(reply)
                if not 0 <= acknowledged <= total:
                    raise HTTPException(502, "Google acknowledged an invalid upload range.")
                if acknowledged > offset:
                    failures = 0
                elif not probe or acknowledged == total:
                    failures += 1
                offset, probe = acknowledged, acknowledged == total
                continue
            _check(reply)
            result = reply.json()
            if not result.get("id"):
                break
            return result
    raise HTTPException(
        502, "Upload completion could not be confirmed. Check the destination before retrying."
    )


def archive(http, media: Path, metadata):
    filename = (metadata.get("title") or media.stem).strip()
    if not filename.lower().endswith(".mp4"):
        filename += ".mp4"
    result = _upload(
        http,
        API + "/upload/drive/v3/files",
        {"fields": "id,webViewLink"},
        {"name": filename, "mimeType": "video/mp4"},
        media,
    )
    return {
        "id": result["id"],
        "url": result.get("webViewLink") or "https://drive.google.com/open?id=" + result["id"],
    }


def _video_body(metadata):
    title = str(metadata.get("title") or "").strip()
    description = str(metadata.get("description") or "").strip()
    privacy = metadata.get("privacy", "private")
    if not title or len(title) > 100 or any(c in title + description for c in "<>"):
        raise HTTPException(
            422, "YouTube requires a title of 1–100 characters and disallows angle brackets."
        )
    if len(description.encode("utf-8")) > 5000:
        raise HTTPException(422, "The YouTube description exceeds 5,000 UTF-8 bytes.")
    if privacy not in ("private", "unlisted", "public"):
        raise HTTPException(422, "Select a YouTube privacy setting.")
    tags = metadata.get("tags") or []
    if not isinstance(tags, list) or any(
        not isinstance(tag, str) or not tag.strip() for tag in tags
    ):
        raise HTTPException(422, "YouTube tags must be nonempty text.")
    tag_size = len(",".join(tags)) + 2 * sum(" " in tag for tag in tags)
    if tag_size > 500:
        raise HTTPException(422, "The YouTube tag list exceeds 500 characters.")
    snippet = {"title": title, "description": description, "categoryId": "22"}
    if tags:
        snippet["tags"] = tags
    status = {"privacyStatus": privacy}
    if metadata.get("made_for_kids") is not None:
        if type(metadata["made_for_kids"]) is not bool:
            raise HTTPException(422, "Select a valid YouTube audience setting.")
        status["selfDeclaredMadeForKids"] = metadata["made_for_kids"]
    return {"snippet": snippet, "status": status}


class Processing(HTTPException):
    """The video exists but is still being processed by YouTube."""


def attach_cover(http, video_id, image, polls=3):
    # Shorts covers must be submitted after processing succeeds. Poll briefly and allow
    # a cover-only retry if processing outlasts the local job.
    for iteration in range(polls):
        state = http.get(
            YOUTUBE + "/youtube/v3/videos",
            params={
                "id": video_id,
                "part": "processingDetails",
                "fields": "items(processingDetails/processingStatus)",
            },
        )
        _check(state)
        rows = state.json().get("items", [])
        processing = rows[0].get("processingDetails", {}).get("processingStatus") if rows else None
        if processing == "succeeded":
            break
        if processing in ("failed", "terminated"):
            raise HTTPException(
                409, "YouTube could not process this video. Inspect the upload in Studio."
            )
        if iteration + 1 < polls:
            time.sleep(2)
    else:
        raise Processing(
            409, "YouTube is still processing the video. Retry only the cover after processing."
        )
    with Path(image).open("rb") as photo:
        response = http.post(
            YOUTUBE + "/upload/youtube/v3/thumbnails/set",
            params={"videoId": video_id, "uploadType": "media"},
            headers={
                "Content-Type": "image/jpeg",
                "Content-Length": str(Path(image).stat().st_size),
            },
            content=photo,
        )
    _check(response)


def publish_video(http, media: Path, metadata, thumbnail: Path | None = None):
    body = _video_body(metadata)
    result = _upload(
        http,
        YOUTUBE + "/upload/youtube/v3/videos",
        {"part": "snippet,status", "notifySubscribers": "false"},
        body,
        media,
    )
    video_id = result["id"]
    receipt = {"id": video_id, "url": "https://www.youtube.com/watch?v=" + video_id}
    warnings = []
    effective = result.get("status", {}).get("privacyStatus")
    if effective and effective != body["status"]["privacyStatus"]:
        warnings.append(
            f"YouTube saved this upload as {effective}. Review the API project settings."
        )
    if thumbnail:
        try:
            attach_cover(http, video_id, thumbnail)
        except Processing:
            receipt["cover_pending"] = True
        except Exception as exc:
            detail = (
                exc.detail if isinstance(exc, HTTPException) else "The thumbnail transfer failed."
            )
            warnings.append("The video was uploaded. " + str(detail))
    if warnings:
        receipt["warning"] = " ".join(warnings)
    return receipt
