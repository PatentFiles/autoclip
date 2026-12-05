"""Offline UI checks using the actual hosted bundle and controlled auth/billing endpoints."""

import argparse
import base64
import functools
import json
import re
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright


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
            requests = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def stub(route):
                req = route.request
                if req.method == "OPTIONS":
                    return route.fulfill(
                        status=204,
                        headers={
                            "Access-Control-Allow-Origin": url,
                            "Access-Control-Allow-Credentials": "true",
                            "Access-Control-Allow-Headers": (
                                "authorization,apikey,content-type,x-client-info,x-supaba"
                                "se-api-version"
                            ),
                            "Access-Control-Allow-Methods": "POST,PUT,DELETE,GET,OPTIONS",
                        },
                    )
                requests.append((req.method, req.url))
                cap = {
                    "id": "runpod-clip",
                    "provider": "runpod",
                    "company": True,
                    "byok": False,
                    "input": "file",
                    "min_seconds": 1,
                    "max_seconds": 3600,
                }
                account = {
                    "user_id": "customer",
                    "tier": "regular",
                    "credits_available": 75,
                    "credits_reserved": 0,
                    "providers": ["openai"],
                    "checkout_options": ["topup"],
                    "capabilities": [
                        cap,
                        {
                            "id": "higgsfield-video",
                            "provider": "higgsfield",
                            "company": True,
                            "byok": True,
                            "input": "prompt",
                            "min_seconds": 3,
                            "max_seconds": 20,
                        },
                    ],
                }
                path = req.url.split("cloud.test")[-1]
                if "supabase.co/auth/v1/otp" in req.url:
                    value = {}
                elif path == "/v1/production":
                    value = {"assets": [], "default": None, "can_share": False}
                elif path == "/v1/account":
                    value = account
                elif path == "/v1/quote":
                    value = {"credits": 3}
                elif path == "/v1/jobs" and req.method == "POST":
                    payload = req.post_data_json
                    assert (
                        payload["max_credits"] == 3
                        and payload["youtube_video_id"] == "abcdefghijk"
                        and payload["sponsor_ranges"]
                        == [{"start": 0, "end": 2, "label": "Partner"}]
                    )
                    value = {"id": "unique"}
                elif path == "/v1/jobs":
                    value = []
                elif path.startswith("/v1/keys"):
                    value = {}
                else:
                    value = {}
                    errors.append("Unexpected request: " + req.url)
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
            page.on(
                "requestfailed",
                lambda req: errors.append(f"Request failed {req.url.split('?')[0]} {req.failure}"),
            )
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(url)
            page.get_by_label("Email address").fill("qa@example.invalid")
            page.get_by_role("button", name="Create an account").click()
            page.get_by_role("button", name="Email me a link").click()
            try:
                page.get_by_text("Check your email", exact=False).wait_for(timeout=7000)
            except Exception:
                print(
                    "login state",
                    page.locator("body").inner_text(),
                    "Requests",
                    requests,
                    "errors",
                    errors,
                    flush=True,
                )
                raise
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
            page.get_by_text("Protect sponsor reads", exact=True).click()
            page.get_by_role("button", name="Add protected range").click()
            for label, value in [("Start (s)", "0"), ("End (s)", "2"), ("Sponsor", "Partner")]:
                page.get_by_label(label, exact=True).fill(value)
            page.get_by_role("button", name="Get quote").click()
            page.get_by_text("3 credits from your balance").wait_for()
            assert not any(m == "POST" and u.endswith("/v1/jobs") for m, u in requests)
            page.get_by_role("button", name="Confirm and start").click()
            page.get_by_role("heading", name="My jobs").wait_for()
            page.get_by_role("link", name="Plan & credits").click()
            page.get_by_text("75", exact=True).wait_for()
            page.get_by_role("link", name="API keys").click()
            page.get_by_text("Saved providers · OpenAI").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            assert not errors, errors
            print(
                "PASS",
                device,
                (
                    "hosted login, quote, sponsor ranges, confirmed submission, account, "
                    "own keys; no external HTTP."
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
