"""Exercise compute selection in a real browser with isolated API transport.

Build the cloud UI with VITE_SUPABASE_URL=https://autoclipqa.supabase.co,
VITE_SUPABASE_PUBLISHABLE_KEY=sb_publishable_phase7_qa_only and
VITE_CLOUD_API_URL=https://cloud.test, then run this script. The test never
contacts a real user account, processing provider or storage bucket.
"""

import argparse
import contextlib
import functools
import importlib
import json
import re
import sys
import threading
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packaging" / "qa"))
# Reuse the existing account/storage fixture without touching production data.
_music_qa = importlib.import_module("music_video_studio_qa")
USER, MusicTransport, session = _music_qa.USER, _music_qa.MusicTransport, _music_qa.session

DEVICE = "eaa5acc3-b321-4a31-8451-238c605a9c31"
PROJECT = str(uuid.uuid4())
SONG = str(uuid.uuid4())
VIDEO = str(uuid.uuid4())
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--dist", type=Path, default=ROOT / "dist")
parser.add_argument("--browser", choices=["chromium", "firefox", "webkit"], default="chromium")
args = parser.parse_args()
DIST = str(args.dist.resolve())
OUT = ROOT / ".qa-evidence" / "compute"
OUT.mkdir(parents=True, exist_ok=True)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.split("?", 1)[0].split("#", 1)[0].startswith("/online"):
            self.path = "/index.html"
        super().do_GET()


class Transport(MusicTransport):
    def __init__(self, origin):
        super().__init__(origin)
        self.render_payloads = []
        self.quote_queries = []
        self.native_connects = []
        self.linked = False
        self.project = {
            "id": PROJECT,
            "user_id": USER,
            "title": "Compute test",
            "kind": "music",
            "profile_id": None,
            "settings": {},
        }
        self.sources = [
            {
                "id": SONG,
                "name": "Master.wav",
                "media_type": "audio",
                "duration_seconds": 4,
                "storage_path": USER + "/uploads/song.wav",
                "size_bytes": 100,
                "audio_count": 1,
                "width": 0,
                "height": 0,
            },
            {
                "id": VIDEO,
                "name": "Camera.mp4",
                "media_type": "video",
                "duration_seconds": 6,
                "storage_path": USER + "/uploads/camera.mp4",
                "size_bytes": 100,
                "audio_count": 1,
                "width": 160,
                "height": 90,
            },
        ]
        self.revision = 1
        self.timeline = {
            "version": 2,
            "type": "music_video",
            "song_id": SONG,
            "duration": 4,
            "style": "cinematic",
            "look": "natural",
            "captions_enabled": False,
            "captions": [],
            "beat_analysis": {
                "bpm": 120,
                "confidence": 0.8,
                "reliable": True,
                "rms": [0.1, 0.3] * 10,
                "energy": [0.1, 0.6],
            },
            "shots": [
                {
                    "id": str(uuid.uuid4()),
                    "source_id": VIDEO,
                    "start": 0,
                    "end": 4,
                    "source_start": 0,
                    "transition": "cut",
                    "transition_seconds": 0,
                    "grade": {
                        "exposure": 0,
                        "contrast": 1,
                        "saturation": 1,
                        "gamma": 1,
                        "warmth": 0,
                        "look": "natural",
                    },
                    "sync": "manual",
                }
            ],
        }

    def __call__(self, route):
        path = urlsplit(route.request.url).path
        req = route.request
        if req.method == "OPTIONS":
            return super().__call__(route)
        if path == "/v1/compute":
            data = {
                "cloud": {"available": True, "backend": "cpu"},
                "generation_enabled": False,
                "devices": [
                    {
                        "id": DEVICE,
                        "name": "QA computer",
                        "platform": "Windows",
                        "online": True,
                        "hardware": {"gpu_available": False, "cpu_available": True},
                    }
                ],
            }
        elif path == "/v1/production":
            data = {"assets": [], "default": None, "included_music": True, "can_share": False}
        elif path.endswith("/music/quote"):
            query = parse_qs(urlsplit(req.url).query)
            self.quote_queries.append(query)
            local = query.get("compute_target") == ["local"]
            data = {
                "available": True,
                "total": 0 if local else 36,
                "render": 0 if local else 30,
                "shot_grading": 0 if local else 6,
                "lyric_captions": 0,
                "dense_editing": 0,
                "resolution": "1080p",
                "revision": 1,
                "width": 1920,
                "height": 1080,
                "minutes": 1,
                "render_format": "mp4",
                "codec": "h264",
            }
        elif path.endswith("/music/render"):
            self.render_payloads.append(req.post_data_json)
            data = {
                "job_id": str(uuid.uuid4()),
                "credits": req.post_data_json["max_credits"],
                "status": "queued",
            }
        elif path.startswith("/api/companion/"):
            if path.endswith("/connect"):
                self.native_connects.append(req.post_data_json)
                self.linked = True
            if path.endswith("/disconnect"):
                self.linked = False
            data = {
                "connected": self.linked,
                "device_id": DEVICE if self.linked else None,
                "user_id": USER if self.linked else None,
                "name": "QA computer",
                "hardware": {"gpu_available": False},
                "configured": True,
            }
        else:
            return super().__call__(route)
        return route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(data),
            headers={
                "Access-Control-Allow-Origin": self.origin,
                "Access-Control-Allow-Headers": "authorization,apikey,content-type,x-client-info",
            },
        )


server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=DIST))
threading.Thread(target=server.serve_forever, daemon=True).start()
origin = f"http://127.0.0.1:{server.server_port}"
results = []
with sync_playwright() as pw:
    for width in [1280, 390]:
        browser = getattr(pw, args.browser).launch(headless=True)
        context = browser.new_context(
            viewport={"width": width, "height": 860}, service_workers="block"
        )
        transport = Transport(origin)
        context.tracing.start(screenshots=True, snapshots=True, sources=True)

        def isolate(route, _request=None, *, fixture=transport):
            target = urlsplit(route.request.url)
            # Only our loopback static fixture may use the network. All other
            # requests, including an unexpected HTTP origin, stay intercepted.
            if target.scheme + "://" + target.netloc == origin and not target.path.startswith(
                "/api/companion/"
            ):
                return route.continue_()
            return fixture(route)

        context.route("**/*", isolate)
        auth_session = session()
        context.add_init_script(
            script="localStorage.setItem('sb-autoclipqa-auth-token',"
            + json.dumps(json.dumps(auth_session))
            + ")"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e, found=errors: found.append(str(e)))
        try:
            page.goto(origin + "/#/music/editor/" + PROJECT, wait_until="domcontentloaded")
            page.get_by_role("heading", name="Magnetic timeline").wait_for(timeout=15000)
            panel = page.get_by_role("region", name="Processing options")
            panel.get_by_role("button", name=re.compile("My computer")).click()
            panel.get_by_label("Computer", exact=True).select_option(DEVICE)
            panel.get_by_label("Acceleration", exact=True).select_option("cpu")
            assert panel.locator('option[value="gpu"]').is_disabled()
            page.get_by_role("button", name="Calculate exact render quote").click()
            page.get_by_text("0 cloud processing credits · Local", exact=True).wait_for()
            page.get_by_role("button", name="Confirm & render video").click()
            page.get_by_text(re.compile("Render queued")).wait_for()
            payload = transport.render_payloads[-1]
            assert (
                payload["compute_target"] == "local"
                and payload["hardware"] == "cpu"
                and payload["device_id"] == DEVICE
                and payload["max_credits"] == 0
            ), payload
            panel.get_by_role("button", name=re.compile("Online cloud")).click()
            page.get_by_role("button", name="Calculate exact render quote").click()
            page.get_by_text("36 credits", exact=True).wait_for()
            panel.get_by_role("button", name=re.compile("My computer")).click()
            page.get_by_role("button", name="Confirm & render video").wait_for(state="hidden")
            assert page.get_by_role("button", name="Confirm & render video").count() == 0, (
                "quote must be invalidated"
            )
            assert "device_id" not in transport.quote_queries[-1], transport.quote_queries[-1]
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+2")
            page.goto(origin + "/#/new")
            page.get_by_role("tab", name="Podcast", exact=True).wait_for()
            assert page.get_by_role("tab", name="Scene animation", exact=True).count() == 0
            assert page.get_by_role("tab", name="Music video", exact=True).count() == 1
            assert page.get_by_role("tab").count() == 3
            page.goto(origin + "/online#/processing")
            page.get_by_role("heading", name="Processing & desktop apps").wait_for(timeout=15000)
            assert not transport.native_connects, "Opening the workspace must not pair a device"
            page.get_by_role("button", name="Connect this computer", exact=True).click()
            page.get_by_role("button", name="Disconnect computer", exact=True).wait_for()
            assert (
                transport.native_connects
                and transport.native_connects[-1]["access_token"] == auth_session["access_token"]
            )
            assert "refresh_token" not in transport.native_connects[-1]
            assert len(transport.native_connects) == 1, (
                "Pairing must follow one explicit user action"
            )
            assert page.get_by_label("Computer", exact=True).input_value() == DEVICE
            assert not errors, errors
            assert not transport.errors, transport.errors
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+2")
            page.screenshot(path=str(OUT / f"compute-{args.browser}-{width}.png"), full_page=True)
            results.append(
                {
                    "width": width,
                    "local_zero_credit_render": True,
                    "local_payload_device": payload["device_id"],
                    "gpu_disabled_without_hardware": True,
                    "quote_invalidated_on_switch": True,
                    "generation_hidden": True,
                    "native_connection": True,
                    "javascript_errors": errors,
                }
            )
        except Exception:
            # Synthetic account only: keep useful failure evidence without
            # hiding the original exception or changing any assertion.
            with contextlib.suppress(Exception):
                page.screenshot(
                    path=str(OUT / f"failed-{args.browser}-{width}.png"), full_page=True
                )
                (OUT / f"failed-{args.browser}-{width}.txt").write_text(
                    page.locator("body").inner_text(), encoding="utf-8"
                )
            raise
        finally:
            with contextlib.suppress(Exception):
                context.tracing.stop(path=str(OUT / f"trace-{args.browser}-{width}.zip"))
            browser.close()
server.shutdown()
# This file exists only after both viewport runs finish their assertions.
(OUT / "results.json").write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
print(json.dumps(results, indent=2))
