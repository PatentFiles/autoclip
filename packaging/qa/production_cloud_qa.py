"""Offline UI checks using the actual hosted bundle and controlled auth/billing endpoints."""

import argparse
import base64
import functools
import json
import re
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import expect, sync_playwright


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def jwt_part(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def run(folder, device):
    server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=folder))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", headless=True)
        try:
            context = browser.new_context(viewport={"width": device, "height": 850})
            page = context.new_page()
            errors = []
            posted = []
            uploaded = []
            saved = {"default": None}
            page.on("pageerror", lambda e: errors.append(str(e)))
            bed = {
                "id": "87d342c6-25fe-4e90-b9ad-1f71953b68c0",
                "name": "Catalog beat",
                "kind": "music",
                "shared": True,
            }
            ident = {
                "id": "794b7dbe-b295-4fa8-8345-870646573d19",
                "name": "Ident",
                "kind": "intro",
                "shared": False,
            }
            preset_id = "7654d62c-89fa-4c3a-9775-08238ff66029"
            upload_path = (
                "ea511879-0a17-4f76-b4f4-482379d3e307/uploads/5032fd7d-a17f-46d0-81a4-f05"
                "cf95243a9.wav"
            )
            asset_list = [bed]

            def stub(route):
                req = route.request
                if req.method == "OPTIONS":
                    return route.fulfill(
                        status=204,
                        headers={
                            "Access-Control-Allow-Origin": url,
                            "Access-Control-Allow-Credentials": "true",
                            "Access-Control-Allow-Headers": req.headers.get(
                                "access-control-request-headers",
                                "authorization,apikey,content-type",
                            ),
                            "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
                        },
                    )
                cap = {
                    "id": "runpod-clip",
                    "provider": "runpod",
                    "company": True,
                    "byok": False,
                    "input": "file",
                    "min_seconds": 1,
                    "max_seconds": 3600,
                }
                path = req.url.split("cloud.test")[-1]
                if path == "/v1/account":
                    value = {
                        "user_id": "customer",
                        "tier": "regular",
                        "credits_available": 55,
                        "credits_reserved": 0,
                        "providers": [],
                        "checkout_options": [],
                        "capabilities": [cap],
                    }
                elif path == "/v1/production":
                    value = {"assets": asset_list, **saved, "can_share": True}
                elif path.endswith("/preview"):
                    assert bed["id"] in path
                    value = {
                        "url": (
                            "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAI"
                            "A+AAACABAAZGF0YQAAAAA="
                        )
                    }
                elif path == "/v1/production/presets":
                    p = req.post_data_json
                    value = {"id": preset_id, "mix": p["mix"], "is_default": p["make_default"]}
                    if p["make_default"]:
                        saved["default"] = {"id": preset_id, "mix": p["mix"]}
                elif path == "/v1/uploads":
                    assert req.post_data_json["name"] == "Ident.wav"
                    value = {"bucket": "autoclip-media", "token": "fake", "path": upload_path}
                elif "supabase.co/storage/v1/object/upload/sign/" in req.url:
                    uploaded.append(req.method)
                    value = {"Key": "autoclip-media/" + upload_path}
                elif path == "/v1/production/assets":
                    p = req.post_data_json
                    assert p == {
                        "name": "Ident",
                        "path": upload_path,
                        "kind": "intro",
                        "shared": False,
                    }
                    asset_list.append(ident)
                    value = ident
                elif path == "/v1/quote":
                    posted.append(req.post_data_json)
                    value = {"credits": 3}
                elif path == "/v1/jobs":
                    value = []
                else:
                    errors.append(req.url)
                    value = {}
                route.fulfill(
                    status=200,
                    headers={
                        "Access-Control-Allow-Origin": url,
                        "Access-Control-Allow-Credentials": "true",
                    },
                    content_type="application/json",
                    body=json.dumps(value),
                )

            context.route(re.compile(r"^https://"), stub)
            page.goto(url)
            now = int(time.time())
            user = {
                "id": "ea511879-0a17-4f76-b4f4-482379d3e307",
                "aud": "authenticated",
                "role": "authenticated",
                "email": "qa@example.invalid",
                "app_metadata": {},
                "user_metadata": {},
                "identities": [],
                "created_at": "2026-12-05T00:00:00Z",
            }
            token = (
                jwt_part({"alg": "HS256", "typ": "JWT"})
                + "."
                + jwt_part(
                    {"sub": user["id"], "iat": now, "exp": now + 7200, "role": "authenticated"}
                )
                + ".Zml4dHVyZQ"
            )
            session = {
                "access_token": token,
                "refresh_token": "test-fixture",
                "expires_at": now + 7200,
                "expires_in": 7200,
                "token_type": "bearer",
                "user": user,
            }
            page.evaluate(
                "(s)=>localStorage.setItem('sb-autoclipqa-auth-token',JSON.stringify(s))", session
            )
            page.reload()
            page.get_by_role("heading", name="Create a project").wait_for()
            page.wait_for_selector("select")
            page.get_by_role("combobox").filter(
                has=page.locator("option[value=youtube]")
            ).select_option("youtube")
            page.get_by_label("YouTube video link").fill("https://youtu.be/abcdefghijk")
            page.get_by_text("Music, intro & outro", exact=True).click()
            page.get_by_role("combobox").filter(
                has=page.locator("option", has_text="Catalog beat")
            ).select_option(bed["id"])
            expect(page.get_by_role("button", name="Get quote")).to_be_disabled(timeout=5000)
            page.get_by_role("button", name="Preview music").click()
            page.locator(".cloud-production audio").wait_for()
            page.locator(".cloud-production-row input[type=file]").first.set_input_files(
                {"name": "Ident.wav", "mimeType": "audio/wav", "buffer": b"RIFF-synthetic"}
            )
            page.get_by_role("button", name="Preview intro").wait_for()
            assert uploaded == ["PUT"], uploaded
            page.get_by_role("button", name="Save as account default").click()
            page.get_by_text("Saved as your default production mix.").wait_for()
            assert saved["default"]["mix"] == {
                "music": bed["id"],
                "intro": ident["id"],
                "outro": None,
                "gain_db": -24,
            }
            page.get_by_role("button", name="Get quote").click()
            page.get_by_text("3 credits from your balance").wait_for()
            assert posted[-1]["production_preset_id"] == preset_id
            page.reload()
            page.get_by_text("Music, intro & outro", exact=True).click()
            page.get_by_role("button", name="Preview intro").wait_for()
            assert (
                page.get_by_role("combobox")
                .filter(has=page.locator("option", has_text="Catalog beat"))
                .input_value()
                == bed["id"]
            )
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth+1")
            assert not errors, errors
            print(
                "PASS",
                device,
                (
                    "catalog audition, private ident upload, signed-object handoff, "
                    "dirty quote gate, saved default, preset copied into quote and "
                    "restored on reload."
                ),
            )
        finally:
            browser.close()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder")
    args = parser.parse_args()
    for width in (1280, 390):
        run(args.folder, width)
