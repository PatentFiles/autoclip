"""Real browser checks for AutoClip Music Video Studio and responsive editing.

Uses Chromium/Firefox/WebKit and actual native file pickers. Only outbound
Supabase Auth/Storage and hosted API transport use isolated QA fixtures;
backend ownership, media analysis and rendering have separate PostgreSQL/
FFmpeg integration tests. No production account, database or vendor is used.
"""

from __future__ import annotations

import base64
import functools
import io
import json
import re
import threading
import time
import uuid
import wave
from email import policy
from email.parser import BytesParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dist"
OUT = ROOT / ".qa-evidence" / "music-video"
USER = "ea511879-0a17-4f76-b4f4-482379d3e307"
CODEC = "wav"

# Six seconds of black H.264 video, 160x90, 1 fps, with fast-start metadata.
# This tiny self-contained fixture avoids an FFmpeg dependency for browser QA.
# Generated with: ffmpeg -f lavfi -i color=c=black:s=160x90:r=1 -t 6
#   -c:v libx264 -preset ultrafast -pix_fmt yuv420p -movflags +faststart -an camera.mp4
# Then copied with -bsf:v filter_units=remove_types=6 to omit encoder text.
CAMERA_MP4 = base64.b64decode(
    "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAM7bW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAA"
    "F3AAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAA"
    "AAAAAAAAAAAAAAAAAAAAAgAAAmZ0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAF3AAAAAAAAAAAAAA"
    "AAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAKAAAABaAAAAAAAkZWR0cwAAABxlbHN0"
    "AAAAAAAAAAEAABdwAAAAAAABAAAAAAHebWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAABAAAABgABVxAAAAAAALWhk"
    "bHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABiW1pbmYAAAAUdm1oZAAAAAEAAAAAAAAA"
    "AAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAUlzdGJsAAAAuXN0c2QAAAAAAAAAAQAAAKlh"
    "dmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAKAAWgBIAAAASAAAAAAAAAABFUxhdmM2MS4xOS4xMDEgbGlieDI2"
    "NAAAAAAAAAAAAAAAGP//AAAAL2F2Y0MBQsAK/+EAGGdCwAraCjfkwEQAAAMABAAAAwAIPEiagAEABGjOD8gAAAAQ"
    "cGFzcAAAAAEAAAABAAAAFGJ0cnQAAAAAAAADsQAAAJIAAAAYc3R0cwAAAAAAAAABAAAABgAAQAAAAAAUc3RzcwAA"
    "AAAAAAABAAAAAQAAABxzdHNjAAAAAAAAAAEAAAABAAAABgAAAAEAAAAsc3RzegAAAAAAAAAAAAAABgAAADwAAAAK"
    "AAAACgAAAAoAAAAKAAAACgAAABRzdGNvAAAAAAAAAAEAAANrAAAAYXVkdGEAAABZbWV0YQAAAAAAAAAhaGRscgAA"
    "AAAAAAAAbWRpcmFwcGwAAAAAAAAAAAAAAAAsaWxzdAAAACSpdG9vAAAAHGRhdGEAAAABAAAAAExhdmY2MS43LjEw"
    "MwAAAAhmcmVlAAAAdm1kYXQAAAA4ZYiEOiYoAAkCycnJycnJycnJ111111111111111111111111111111111111"
    "111111111111114AAAAGQZogFqB7AAAABkGaQBegewAAAAZBmmAXoHsAAAAGQZqAF6B7AAAABkGaoBegew=="
)


@functools.lru_cache(maxsize=1)
def master_wav():
    """Four seconds of valid PCM audio, matching the registered source metadata."""
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(bytes(4 * 16000 * 2))
    return output.getvalue()


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        return


def session():
    def jwt_part(v):
        return base64.urlsafe_b64encode(json.dumps(v).encode()).rstrip(b"=").decode()

    now = int(time.time())
    token = (
        jwt_part({"alg": "HS256", "typ": "JWT"})
        + "."
        + jwt_part(
            {
                "sub": USER,
                "iat": now,
                "exp": now + 7200,
                "role": "authenticated",
            }
        )
        + ".fixture"
    )
    return {
        "access_token": token,
        "refresh_token": "testing-only",
        "expires_at": now + 7200,
        "expires_in": 7200,
        "token_type": "bearer",
        "user": {
            "id": USER,
            "aud": "authenticated",
            "role": "authenticated",
            "email": "music.qa@example.invalid",
            "app_metadata": {},
            "user_metadata": {},
            "identities": [],
            "created_at": "2026-12-05T00:00:00Z",
        },
    }


class MusicTransport:
    def __init__(self, origin):
        self.origin = origin
        self.project = None
        self.sources = []
        self.uploads = {}
        self.signed_paths = []
        self.events = []
        self.timeline = None
        self.revision = 0
        self.errors = []

    def __call__(self, route):
        req = route.request
        if req.method == "OPTIONS":
            return route.fulfill(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": self.origin,
                    "Access-Control-Allow-Headers": (
                        "authorization,apikey,content-type,x-client-info"
                    ),
                    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
                },
            )
        url = urlsplit(req.url)
        path = url.path
        data = (
            req.post_data_json
            if req.post_data and "json" in req.headers.get("content-type", "")
            else {}
        )
        self.events.append([req.method, path])
        response = []
        status = 200
        if url.hostname == "autoclipqa.supabase.co":
            if path.startswith("/auth/v1/"):
                response = {"id": USER, "email": "music.qa@example.invalid"}
            elif path == "/rest/v1/autoclip_profiles":
                item = {
                    "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, "music-profile")),
                    "user_id": USER,
                    "name": "britonthebeat",
                    "active": True,
                }
                response = [item]
            elif path == "/rest/v1/autoclip_projects":
                if req.method == "POST":
                    self.project = {
                        "id": str(uuid.uuid4()),
                        "user_id": USER,
                        "title": data.get("title", "Demo"),
                        "kind": "music",
                        "profile_id": None,
                        "settings": {},
                    }
                    response = {"id": self.project["id"]}
                else:
                    response = self.project or []
            elif path == "/rest/v1/autoclip_project_recordings":
                response = list(self.sources)
            elif path == "/rest/v1/autoclip_project_timelines":
                response = (
                    {"document": self.timeline, "revision": self.revision} if self.timeline else []
                )
            elif path == "/storage/v1/object/sign/autoclip-media":
                # Storage returns a path relative to /storage/v1. The SDK
                # prefixes its own base URL; an absolute URL here becomes a
                # malformed /storage/v1https://... preview request.
                files = data.get("paths", [])
                response = [
                    {
                        "signedURL": "/object/sign/autoclip-media/" + x + "?token=qa-only",
                        "path": x,
                        "error": None,
                    }
                    for x in files
                ]
            elif path.startswith("/storage/v1/object/upload/sign/autoclip-media/"):
                key = path.split("autoclip-media/", 1)[1]
                uploaded = req.post_data_buffer or b""
                content_type = req.headers.get("content-type", "")
                if content_type.startswith("multipart/form-data"):
                    # The browser SDK wraps File objects with cache-control in
                    # multipart data. Store the file part, not its MIME envelope.
                    message = BytesParser(policy=policy.default).parsebytes(
                        ("Content-Type: " + content_type + "\r\n\r\n").encode() + uploaded
                    )
                    files = [part for part in message.iter_parts() if part.get_filename()]
                    assert len(files) == 1, "Each signed upload must contain one media file"
                    uploaded = files[0].get_payload(decode=True)
                self.uploads[key] = uploaded
                response = {"Key": "autoclip-media/" + key}
            elif path.startswith("/storage/v1/object/sign/autoclip-media/"):
                # Native media controls parse these previews. Empty/fake file
                # bodies leave duration non-finite and trigger WebKit's native
                # Duration formatter. Serve the actual valid upload bytes.
                key = unquote(path.removeprefix("/storage/v1/object/sign/autoclip-media/"))
                audio = Path(key).suffix.lower() == ".wav"
                body = self.uploads.get(key) or (master_wav() if audio else CAMERA_MP4)
                headers = {
                    "Access-Control-Allow-Origin": self.origin,
                    "Accept-Ranges": "bytes",
                }
                status = 200
                requested = re.fullmatch(r"bytes=(\d+)-(\d*)", req.headers.get("range", ""))
                if requested:
                    total = len(body)
                    start = int(requested[1])
                    end = min(int(requested[2]) if requested[2] else total - 1, total - 1)
                    if start > end:
                        route.fulfill(status=416, headers={"Content-Range": f"bytes */{total}"})
                        return
                    headers["Content-Range"] = f"bytes {start}-{end}/{total}"
                    body, status = body[start : end + 1], 206
                route.fulfill(
                    status=status,
                    content_type="audio/wav" if audio else "video/mp4",
                    headers=headers,
                    body=body,
                )
                return
            elif path.startswith("/storage/"):
                status = 404
                self.errors.append("Unexpected storage request " + path)
                response = {"detail": "Unimplemented QA storage route"}
        elif url.hostname == "cloud.test":
            if path == "/v1/compute":
                response = {
                    "cloud": {"available": True, "backend": "cpu"},
                    "generation_enabled": False,
                    "devices": [],
                }
            elif path == "/v1/account":
                response = {
                    "user_id": USER,
                    "tier": "pro",
                    "credits_available": 500,
                    "credits_reserved": 0,
                    "offers": [],
                    "providers": [],
                }
            elif path == "/v1/uploads":
                key = USER + "/uploads/" + str(uuid.uuid4()) + Path(data["name"]).suffix.lower()
                response = {"bucket": "autoclip-media", "path": key, "token": "signed-qa-only"}
                self.signed_paths.append(key)
            elif re.match(r"^/v1/studio/projects/[a-f\d-]+/recordings$", path):
                key = data["path"]
                assert key in self.uploads, "Registration must happen after upload"
                is_video = Path(data["name"]).suffix.lower() in (".mp4", ".mov", ".webm")
                item = {
                    "id": str(uuid.uuid4()),
                    "name": data["name"],
                    "media_type": "video" if is_video else "audio",
                    "duration_seconds": 6 if is_video else 4,
                    "storage_path": key,
                    "size_bytes": len(self.uploads[key]),
                    "audio_count": 1,
                    "width": 160 if is_video else 0,
                    "height": 90 if is_video else 0,
                }
                self.sources.append(item)
                response = item
            elif path.endswith("/music/plan"):
                # The actual server planner is tested separately against
                # real media, Supabase roles and PostgreSQL. Here fixture UI
                # consumes a structural edit returned from that API.
                if not any(x["media_type"] == "audio" for x in self.sources):
                    self.errors.append("Plan attempted without song")
                song = next(x for x in self.sources if x["media_type"] == "audio")
                videos = [x for x in self.sources if x["media_type"] == "video"]
                doc = {
                    "version": 2,
                    "type": "music_video",
                    "song_id": song["id"],
                    "duration": 4.0,
                    "style": data["style"],
                    "look": data["look"],
                    "captions_enabled": False,
                    "captions": [],
                    "beat_analysis": {
                        "bpm": 120,
                        "confidence": 0.8,
                        "reliable": True,
                        "rms": [0.1, 0.3, 0.2, 0.7] * 40,
                        "energy": [0.1, 0.3, 0.6, 0.3],
                    },
                    "shots": [
                        {
                            "id": str(uuid.uuid4()),
                            "source_id": v["id"],
                            "start": i * 2,
                            "end": (i + 1) * 2,
                            "source_start": 0,
                            "transition": "cut" if i == 0 else "dissolve",
                            "transition_seconds": 0 if i == 0 else 0.25,
                            "grade": {
                                "exposure": 0,
                                "contrast": 1,
                                "saturation": 1,
                                "gamma": 1,
                                "warmth": 0,
                                "look": data["look"],
                            },
                            "sync": "manual",
                        }
                        for i, v in enumerate(videos[:2])
                    ],
                }
                self.timeline = doc
                self.revision += 1
                response = {
                    "document": doc,
                    "revision": self.revision,
                    "sync_review_count": 1,
                    "captions_status": "off",
                }
            elif path.endswith("/music/timeline"):
                if req.method == "PUT":
                    self.timeline = data["document"]
                    self.revision += 1
                    response = {"revision": self.revision, "document": self.timeline}
                else:
                    response = {"revision": self.revision, "document": self.timeline}
            elif path.endswith("/music/quote"):
                response = {
                    "available": False,
                    "total": 36,
                    "render": 30,
                    "shot_grading": 3,
                    "lyric_captions": 3,
                    "dense_editing": 0,
                    "resolution": "1080p",
                    "revision": self.revision,
                    "width": 1920,
                    "height": 1080,
                    "minutes": 1,
                    "render_format": "mp4",
                    "codec": "h264",
                }
            else:
                status = 404
                self.errors.append("Unexpected " + req.method + " " + path)
                response = {"detail": "Unimplemented QA transport route"}
        else:
            status = 404
            self.errors.append("Other origin " + url.netloc)
            response = {"message": "Unrecognized origin"}
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(response),
            headers={
                "Access-Control-Allow-Origin": self.origin,
                "Access-Control-Allow-Headers": "authorization,apikey,content-type,x-client-info",
                "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
            },
        )


def run(engine="chromium", width=390, offline=False):
    OUT.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(DIST)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as pw:
        browser = getattr(pw, engine).launch(headless=True)
        try:
            context = browser.new_context(viewport={"width": width, "height": 860})
            transport = MusicTransport(origin)
            context.route(re.compile(r"^https://"), transport)
            context.add_init_script(
                script="localStorage.setItem('sb-autoclipqa-auth-token',"
                + json.dumps(json.dumps(session()))
                + ")"
            )
            page = context.new_page()
            exceptions = []

            def page_error(error):
                exceptions.append(str(error))
                # Keep the native/application stack in CI logs; the strict
                # no-page-errors assertion below remains unchanged.
                print("PAGE_ERROR", str(error), getattr(error, "stack", ""), flush=True)

            page.on("pageerror", page_error)
            page.goto(origin + "/#/new?mode=music", wait_until="domcontentloaded")
            page.get_by_role("heading", name="Create your music video").wait_for(timeout=14000)
            assert page.locator(".mv-style-card").count() == 14
            assert page.locator(".mv-style-photo").count() == 14
            assert page.locator(".mv-style-card[aria-pressed=true]").count() == 1
            assert page.get_by_label("Color direction").count() == 1
            assert page.locator(".mv-style-photo").first.evaluate(
                "el => getComputedStyle(el).backgroundImage.includes('style-thumbnails.webp')"
            ), "Style cards must load the generated photographic thumbnail asset"
            if width > 850:
                layout = page.evaluate("""() => {
                  const a=document.querySelector('.mv-setup-screen .mv-assets')
                    .getBoundingClientRect();
                  const b=document.querySelector('.mv-setup-screen .mv-director')
                    .getBoundingClientRect();
                  return {height:Math.abs(a.height-b.height),width:Math.abs(a.width-b.width)}
                }""")
                assert layout["height"] < 3 and layout["width"] < 3, layout
            # The actual device input is always accessible. Never hide this
            # user gesture behind a late network operation.
            with page.expect_file_chooser(timeout=6500) as choice:
                page.get_by_role("button", name="+ Upload song").click()
            choice.value.set_files(
                {"name": "master.wav", "mimeType": "audio/wav", "buffer": master_wav()}
            )
            if offline:
                page.get_by_role("alert").filter(has_text="uploading needs").wait_for(timeout=5000)
                assert not transport.uploads
            else:
                try:
                    page.get_by_label("Choose master song").wait_for(timeout=8000)
                    # Exercise the signed URL all the way through the real SDK
                    # and native decoder, rather than accepting a JSON response
                    # accidentally masquerading as a media preview.
                    page.wait_for_function(
                        """() => {
                          const audio = document.querySelector('.mv-audio');
                          return audio && audio.readyState >= 1 &&
                            Number.isFinite(audio.duration) && Math.abs(audio.duration - 4) < .05;
                        }""",
                        timeout=8000,
                    )
                except Exception:
                    print("ALERT_DEBUG", page.locator("[role=alert]").all_inner_texts(), flush=True)
                    print("UI_DEBUG", page.locator("body").inner_text()[:950], flush=True)
                    print("NETWORK_DEBUG", transport.events[-30:], transport.errors, flush=True)
                    print(
                        "MEDIA_DEBUG",
                        page.locator("audio,video").evaluate_all(
                            """els => els.map(el => ({src:el.currentSrc, duration:el.duration,
                              readyState:el.readyState, error:el.error?.message}))"""
                        ),
                        flush=True,
                    )
                    raise
                page.get_by_role("button", name="+ Add videos / mass upload").click()
                page.get_by_role("dialog", name="Add video footage").wait_for()
                with page.expect_file_chooser(timeout=6500) as videos:
                    page.get_by_role("button", name="+ Mass upload videos").click()
                videos.value.set_files(
                    [
                        {
                            "name": "Adam.mp4",
                            "mimeType": "video/mp4",
                            "buffer": CAMERA_MP4,
                        },
                        {
                            "name": "Broll.mp4",
                            "mimeType": "video/mp4",
                            "buffer": CAMERA_MP4,
                        },
                    ]
                )
                page.get_by_role("button", name="Upload 2 video(s)").click()
                page.get_by_role("dialog", name="Add video footage").wait_for(state="hidden")
                page.get_by_role("button", name="Analyze & create edit").wait_for(timeout=11000)
                page.get_by_role("button", name="Analyze & create edit").click()
                page.get_by_role("heading", name="Magnetic timeline").wait_for(timeout=11000)
                assert "/music/editor/" in page.url
                assert page.get_by_role("heading", name="Media browser").count() == 1
                assert page.get_by_label("Timeline zoom").count() == 1
                assert page.get_by_label("Resolution").locator("option").count() == 5
                page.get_by_role("button", name="Split shot 1").click()
                page.get_by_role("button", name="Save edits").click()
                page.get_by_role("button", name="Calculate exact render quote").click()
                page.get_by_text("36 credits").wait_for(timeout=9000)
                assert page.get_by_role("button", name="Confirm & render video").is_disabled()
                assert len(transport.uploads) == 3
                assert len(transport.sources) == 3
            audit_path = ROOT / "node_modules" / "axe-core" / "axe.min.js"
            axe = None
            if audit_path.is_file():
                page.add_script_tag(path=str(audit_path))
                axe = page.evaluate("""async () => {
                  const results=await axe.run(document,{
                    runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}
                  });
                  return results.violations.map(v=>({id:v.id,
                    nodes:v.nodes.slice(0,2).map(n=>n.target)}));
                }""")
            measurements = page.evaluate("""() => ({
                width:innerWidth,scrollWidth:document.documentElement.scrollWidth,
                editorWidth:document.querySelector('.mv-studio').getBoundingClientRect().width,
                panelCount:document.querySelectorAll('.mv-panel').length
            })""")
            assert measurements["scrollWidth"] <= width + 2, measurements
            assert not exceptions, exceptions
            assert not transport.errors, transport.errors
            if axe is not None:
                assert not axe, axe
            image = OUT / f"music-video-{engine}-{width}{'-offline' if offline else ''}.png"
            page.screenshot(path=str(image), full_page=True)
            outcome = {
                "engine": engine,
                "width": width,
                "offline": offline,
                "measurements": measurements,
                "uploads": len(transport.uploads),
                "sources": len(transport.sources),
                "a11y_violations": axe,
                "javascript_errors": exceptions,
                "screenshot": str(image),
                "note": "Actual browser interaction with isolated provider transport",
            }
            print(json.dumps(outcome, indent=2))
            return outcome
        finally:
            browser.close()
            server.shutdown()


if __name__ == "__main__":
    import argparse

    arg = argparse.ArgumentParser()
    arg.add_argument("--browser", choices=("chromium", "firefox", "webkit"), default="chromium")
    arg.add_argument("--width", type=int, default=390)
    arg.add_argument("--offline", action="store_true")
    opts = arg.parse_args()
    run(opts.browser, opts.width, opts.offline)
