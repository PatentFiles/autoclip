"""Phase 7: actual browser file pickers, mobile drawer and podcast UI.

Only outbound Supabase Auth / Storage / cloud API traffic is replaced by a
stateful isolated test transport. Browser behavior is REAL, API responses are
fixtures: this is NOT evidence of production uploads or live Stripe/RunPod.
"""

from __future__ import annotations

import base64
import functools
import json
import os
import re
import threading
import time
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "dist"
OUT = Path(os.getenv("AUTOCLIP_PHASE7_QA_OUT", str(ROOT / ".qa-evidence" / "phase7-mobile")))
OWNER = "ea511879-0a17-4f76-b4f4-482379d3e307"
PROFILE = "da22c9cd-039c-413e-bfa4-9323885b635e"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        return


def jwt_part(value):
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def session_payload():
    now = int(time.time())
    user = {
        "id": OWNER,
        "aud": "authenticated",
        "role": "authenticated",
        "email": "phase7@example.invalid",
        "app_metadata": {},
        "user_metadata": {},
        "identities": [],
        "created_at": "2026-12-05T00:00:00Z",
    }
    token = (
        jwt_part({"alg": "HS256", "typ": "JWT"})
        + "."
        + jwt_part({"sub": OWNER, "iat": now, "exp": now + 7200, "role": "authenticated"})
        + ".test-fixture"
    )
    return {
        "access_token": token,
        "refresh_token": "isolated-fixture",
        "expires_at": now + 7200,
        "expires_in": 7200,
        "token_type": "bearer",
        "user": user,
    }


class MediaTransport:
    def __init__(self, base: str):
        self.base = base
        self.project = None
        self.slots = []
        self.recordings = []
        self.uploaded = {}
        self.registered = []
        self.requests = []
        self.errors = []

    def respond(self, route):
        req = route.request
        if req.method == "OPTIONS":
            return route.fulfill(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": self.base,
                    "Access-Control-Allow-Credentials": "true",
                    "Access-Control-Allow-Headers": req.headers.get(
                        "access-control-request-headers",
                        "authorization,apikey,content-type,x-client-info",
                    ),
                    "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
                },
            )

        parsed = urlsplit(req.url)
        path = parsed.path
        qs = parse_qs(parsed.query)
        payload = (
            req.post_data_json
            if req.post_data and ("json" in req.headers.get("content-type", ""))
            else None
        )
        self.requests.append([req.method, path])
        status = 200
        result = []
        if parsed.hostname == "autoclipqa.supabase.co":
            if path.startswith("/auth/v1/"):
                result = {"id": OWNER, "email": "phase7@example.invalid"}
            elif path.startswith("/storage/v1/object/upload/sign/"):
                # The real supabase-js uploadToSignedUrl sends the bytes in
                # the chosen File; this transport only records them for QA.
                key = path.split("/autoclip-media/", 1)[-1]
                raw = req.post_data_buffer or b""
                self.uploaded[key] = bytes(raw)
                result = {"Key": "autoclip-media/" + key}
            elif path == "/rest/v1/autoclip_profiles":
                if req.method == "GET":
                    profile = {
                        "id": PROFILE,
                        "user_id": OWNER,
                        "active": True,
                        "name": "britonthebeat",
                    }
                    result = (
                        profile
                        if "vnd.pgrst.object" in req.headers.get("accept", "")
                        else [profile]
                    )
            elif path == "/rest/v1/autoclip_projects":
                if req.method == "POST":
                    self.project = {
                        "id": str(uuid.uuid4()),
                        "title": payload.get("title", ""),
                        "user_id": OWNER,
                        "kind": "podcast",
                        "settings": {},
                    }
                    result = self.project
                elif req.method == "GET":
                    result = self.project or []
                    if "vnd.pgrst.object" not in req.headers.get("accept", ""):
                        result = [result] if self.project else []
            elif path == "/rest/v1/autoclip_podcast_episodes":
                result = []
            elif path == "/rest/v1/autoclip_podcast_inputs":
                if req.method == "POST":
                    batch = payload if isinstance(payload, list) else [payload]
                    rows = []
                    for row in batch:
                        new = {
                            **row,
                            "id": str(uuid.uuid4()),
                            "created_at": "2026-12-06T00:00:00Z",
                            "recording_id": None,
                            "target_camera_id": None,
                            "mix_role": row.get("mix_role", "off"),
                        }
                        self.slots.append(new)
                        rows.append(new)
                    result = (
                        rows[0] if "vnd.pgrst.object" in req.headers.get("accept", "") else rows
                    )
                elif req.method == "GET":
                    result = list(self.slots)
                    if qs.get("kind", [""])[0].startswith("eq."):
                        requested = qs["kind"][0][3:]
                        result = [row for row in result if row["kind"] == requested]
                    if qs.get("recording_id", [""])[0] == "is.null":
                        result = [row for row in result if row["recording_id"] is None]
                    if "vnd.pgrst.object" in req.headers.get("accept", ""):
                        result = result[0] if result else {}
                elif req.method == "PATCH":
                    slot = next(
                        (r for r in self.slots if qs.get("id", [""])[0] == "eq." + r["id"]), None
                    )
                    if slot and payload:
                        slot.update(payload)
                    result = []
            elif path == "/rest/v1/autoclip_project_recordings":
                if req.method == "GET":
                    result = list(self.recordings)
                elif req.method == "PATCH":
                    result = []
        elif parsed.hostname == "cloud.test":
            if path == "/v1/compute":
                result = {
                    "cloud": {"available": True, "backend": "cpu"},
                    "generation_enabled": False,
                    "devices": [],
                }
            elif path == "/v1/production":
                result = {"assets": [], "default": None, "can_share": False}
            elif path == "/v1/account":
                result = {
                    "user_id": OWNER,
                    "tier": "pro",
                    "credits_available": 500,
                    "credits_reserved": 0,
                    "providers": [],
                    "checkout_options": [],
                    "offers": [],
                    "capabilities": [],
                }
            elif path == "/v1/uploads":
                name = payload["name"]
                extension = Path(name).suffix.lower()
                file_path = OWNER + "/uploads/" + str(uuid.uuid4()) + extension
                result = {"bucket": "autoclip-media", "path": file_path, "token": "qa-signed-token"}
            elif re.match(r"^/v1/studio/projects/[^/]+/recordings$", path):
                slot_id = payload["slot_id"]
                slot = next((s for s in self.slots if s["id"] == slot_id), None)
                assert slot, "Signed registration must refer to an existing slot"
                assert payload["path"] in self.uploaded, "File bytes must be uploaded first"
                record = {
                    "id": str(uuid.uuid4()),
                    "name": payload["name"],
                    "media_type": "video" if slot["kind"] == "camera" else "audio",
                    "width": 1280 if slot["kind"] == "camera" else 0,
                    "height": 720 if slot["kind"] == "camera" else 0,
                    "size_bytes": len(self.uploaded[payload["path"]]),
                    "duration_seconds": 11.5,
                    "audio_count": 1,
                    "offset_seconds": None,
                    "storage_path": payload["path"],
                }
                self.recordings.append(record)
                slot["recording_id"] = record["id"]
                if not any(s["mix_role"] != "off" for s in self.slots):
                    slot["mix_role"] = "shared"
                self.registered.append([slot["kind"], record["name"]])
                result = record
            else:
                self.errors.append("Unexpected API: " + path)
                status = 404
                result = {"detail": "Fixture API route unavailable"}
        else:
            self.errors.append("Unexpected origin: " + parsed.netloc)
            status = 404
            result = {"message": "QA origin not allowlisted"}
        route.fulfill(
            status=status,
            headers={
                "Access-Control-Allow-Origin": self.base,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Headers": "authorization,apikey,content-type,x-client-info",
                "Access-Control-Allow-Methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
            },
            content_type="application/json",
            body=json.dumps(result),
        )


def evaluate(page, expression):
    return page.evaluate(expression)


def run(browser_kind="chromium", width=390, api_offline=False):
    OUT.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(DIST)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as tool:
        browser_type = getattr(tool, browser_kind)
        browser = browser_type.launch(headless=True)
        try:
            context = browser.new_context(
                viewport={"width": width, "height": 850},
                is_mobile=width < 700 and browser_kind != "firefox",
                has_touch=width < 700 and browser_kind != "firefox",
            )
            store = MediaTransport(base)
            context.route(re.compile(r"^https://"), store.respond)
            page = context.new_page()
            js_errors = []
            page.on("pageerror", lambda e: js_errors.append(str(e)))
            # Seed isolated auth before the first navigation. A mid-load
            # reload can abort Vite's lazy CSS preload in Firefox.
            context.add_init_script(
                script="localStorage.setItem('sb-autoclipqa-auth-token',"
                + json.dumps(json.dumps(session_payload()))
                + ")"
            )
            page.goto(base, wait_until="load")
            page.get_by_role("heading", name=re.compile("New project")).wait_for(timeout=12000)
            page.wait_for_timeout(400)
            layout = evaluate(
                page,
                """() => {
              const bar=document.querySelector('.ac-topbar').getBoundingClientRect();
              const main=document.querySelector('.ac-main').getBoundingClientRect();
              const sidebar=document.querySelector('.ac-sidebar').getBoundingClientRect();
              return {vw:innerWidth,scroll:document.documentElement.scrollWidth,
                headerBottom:bar.bottom,mainTop:main.top,
                sidebarRight:sidebar.right, sidebarWidth:sidebar.width};
            }""",
            )
            assert layout["scroll"] <= layout["vw"] + 1, layout
            assert layout["mainTop"] >= layout["headerBottom"] - 1, layout
            if width <= 720:
                # Regression for the supplied screenshot: the profile/header
                # must not overlap credits/upgrade controls at 320px.
                header = page.evaluate("""() => {
                    const nav=document.querySelector('.ac-topbar .cloud-actions');
                    const rects=[...nav.children].filter(el=>getComputedStyle(el).display!=='none')
                      .map(el=>el.getBoundingClientRect().toJSON());
                    const overlaps=[];
                    for(let i=0;i<rects.length;i++)for(let j=i+1;j<rects.length;j++){
                      const a=rects[i],b=rects[j];
                      if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>1 &&
                         Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)overlaps.push([i,j]);
                    }
                    return {overlaps,rects};
                }""")
                assert not header["overlaps"], header
                button = page.get_by_role("button", name="Open navigation menu")
                assert button.is_visible(), "Mobile should show hamburger"
                assert layout["sidebarRight"] <= 2, layout
                button.click()
                page.get_by_role("link", name="My projects").first.wait_for(state="visible")
                page.wait_for_function(
                    "document.querySelector('.ac-sidebar')?.getBoundingClientRect().left >= -1"
                )
                assert page.get_by_role("button", name="Close menu").is_visible()
                page.keyboard.press("Escape")
                assert page.get_by_role("button", name="Open navigation menu").is_visible()
                assert page.locator(".ac-sidebar").get_attribute("aria-hidden") == "true"
                assert page.locator(".ac-sidebar").evaluate("(node)=>node.hasAttribute('inert')")
                button.click()
                # Backdrop is behind the open drawer: tap the exposed right edge.
                page.mouse.click(width - 8, 100)
                assert page.get_by_role("button", name="Open navigation menu").is_visible()
                # Route changes must close the drawer; navigation labels remain
                # in the menu but cannot remain keyboard-focusable off-screen.
                button.click()
                page.locator('.ac-sidebar a[aria-label="My projects"]').click()
                page.wait_for_url(re.compile(r"#/projects"))
                assert page.locator(".ac-sidebar").get_attribute("aria-hidden") == "true"
                page.evaluate("window.location.hash = '#/new'")
                page.get_by_role("heading", name=re.compile("New project")).wait_for()
            else:
                assert not page.locator(".ac-mobile-menu-button").is_visible()
                assert layout["sidebarRight"] > 2, layout

            page.locator("#mode-podcast").click()
            page.get_by_role("heading", name="New podcast episode").wait_for(timeout=10000)
            page.get_by_label("Episode name").fill("Phase 7 verified microphone session")
            if api_offline:
                # Reproduces the ORIGINAL mobile defect: the native chooser
                # must still open even when the hosted API is not deployed.
                # No success is invented: UI must show a truthful upload error
                # and must not create a project or a fake storage object.
                with page.expect_file_chooser(timeout=6500) as pending:
                    page.get_by_test_id("add-microphone-file").click()
                pending.value.set_files(
                    {
                        "name": "local-microphone.wav",
                        "mimeType": "audio/wav",
                        "buffer": b"RIFF" + bytes(64),
                    }
                )
                page.get_by_role("alert").filter(has_text="file picker is working").first.wait_for(
                    timeout=5000
                )
                assert not store.uploaded and not store.registered
                assert not js_errors, js_errors
                result = {
                    "browser": browser_kind,
                    "width": width,
                    "native_file_chooser": "opened_without_api",
                    "upload": "blocked_with_explanatory_error",
                    "backend_requests": [
                        item
                        for item in store.requests
                        if item[1] in ("/v1/uploads", "/v1/studio/projects/")
                    ],
                    "javascript_errors": js_errors,
                }
                print(json.dumps(result, indent=2))
                return result
            # New microphone button must open actual OS picker in same trusted click.
            with page.expect_file_chooser(timeout=6500) as choice:
                page.get_by_test_id("add-microphone-file").click()
            chooser = choice.value
            assert chooser.is_multiple() is False
            chooser.set_files(
                {
                    "name": "Adam.wav",
                    "mimeType": "audio/wav",
                    "buffer": b"RIFF" + bytes(108),
                }
            )
            page.get_by_text("Adam.wav", exact=True).first.wait_for(timeout=12000)
            assert store.registered[-1] == ["microphone", "Adam.wav"], store.registered

            # Adding another empty microphone preserves old multi-input editing.
            page.get_by_role("button", name="Add empty microphone slot").click()
            page.get_by_text("No microphone recording uploaded").first.wait_for(timeout=8000)
            second = (
                page.locator(".ac-podcast-track")
                .filter(has=page.get_by_text("No microphone recording uploaded"))
                .first
            )
            with page.expect_file_chooser(timeout=6500) as dialog:
                second.locator("input[type=file]").click()
            dialog.value.set_files(
                {
                    "name": "Steve.m4a",
                    "mimeType": "audio/mp4",
                    "buffer": b"M4A" + bytes(64),
                }
            )
            page.get_by_text("Steve.m4a", exact=True).first.wait_for(timeout=12000)
            assert store.registered[-1] == ["microphone", "Steve.m4a"]

            # Camera selection remains available with a native picker.
            with page.expect_file_chooser(timeout=6500) as camera:
                page.get_by_test_id("add-camera-file").click()
            camera.value.set_files(
                {
                    "name": "Wide.mp4",
                    "mimeType": "video/mp4",
                    "buffer": b"ftyp" + bytes(70),
                }
            )
            page.get_by_text("Wide.mp4", exact=True).first.wait_for(timeout=12000)
            assert store.registered[-1] == ["camera", "Wide.mp4"]

            assert not js_errors, js_errors
            assert not store.errors, store.errors
            assert len(store.uploaded) == 3
            # Actual signed-in creator UI is audited independently of the
            # public login/preview smoke. axe-core runs in the real browser.
            axe = ROOT / "node_modules" / "axe-core" / "axe.min.js"
            audit = None
            if axe.is_file():
                page.add_script_tag(path=str(axe))
                audit = page.evaluate(
                    """async () => {
                        const r = await axe.run(document, {
                          runOnly: {type:'tag',
                            values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}
                        });
                        return {
                          passedChecks:r.passes.length,
                          violations:r.violations.map(v=>({
                            id:v.id,impact:v.impact,nodes:v.nodes.length,
                            selectors:v.nodes.slice(0,2).map(n=>n.target)
                          }))
                        };
                    }"""
                )
                assert not audit["violations"], audit["violations"]
            screenshot = OUT / f"phase7-{browser_kind}-{width}-podcast.png"
            page.screenshot(path=str(screenshot), full_page=True)
            final = {
                "browser": browser_kind,
                "width": width,
                "layout": layout,
                "registered": store.registered,
                "upload_count": len(store.uploaded),
                "rendered_slots": len(store.slots),
                "screenshot": str(screenshot),
                "js_errors": js_errors,
                "unexpected_qa_requests": store.errors,
                "accessibility": audit,
                "mode": "Real browser/UI/native file choice; intercepted isolated API/Storage",
            }
            print(json.dumps(final, indent=2))
            return final
        finally:
            browser.close()
            server.shutdown()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", default="chromium", choices=["chromium", "firefox", "webkit"])
    parser.add_argument("--width", type=int, default=390)
    parser.add_argument(
        "--api-offline",
        action="store_true",
        help="Verify native picker still works when processing API is absent.",
    )
    args = parser.parse_args()
    run(args.browser, args.width, args.api_offline)
