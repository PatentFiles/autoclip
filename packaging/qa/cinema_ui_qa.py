"""Exercise browser input and consent with isolated synthetic responses. No provider calls."""

import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from websockets.sync.client import connect

static = Path(tempfile.gettempdir()) / "autoclip-v7-ui-test-dist"
assert (static / "index.html").exists()
events = []
plans = []
renders = []
downloads = []
keys = {"saved": False}


def source(id, title, audio, video):
    return {
        "id": id,
        "title": title,
        "duration_s": 18.4,
        "has_audio": audio,
        "has_video": video,
        "fps": 24,
        "width": 320,
        "height": 180,
    }


def engine(kind, name, hosted=False):
    return {
        "id": name,
        "kind": kind,
        "name": "Higgsfield Kling Flash" if hosted else "Wan scene engine",
        "ready": keys["saved"] if hosted else False,
        "requirements": "Paid provider" if hosted else "16 GB VRAM minimum for this test profile",
        "reason": "Ready" if keys["saved"] and hosted else "Complete setup",
        "hosted": hosted,
        "setup_url": "https://example.org/guide",
        "price_per_second": 0.126 if kind == "motion" else 0.094,
        "assets": []
        if hosted
        else [
            {
                "role": "diffusion",
                "filename": "fixture.safetensors",
                "bytes": 100,
                "folder": "diffusion_models",
                "url": "https://example.org/fixture",
            }
        ],
        "download_bytes": 100,
        "models": [],
        "setup_steps": ["Check model files."],
    }


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(static), **kwargs)

    def log_message(self, *args):
        pass

    def endpoint(self):
        p = urlsplit(self.path).path
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        cmd = self.command
        if cmd != "GET":
            events.append((cmd, p, body))
        if p == "/api/studio/profiles":
            return [
                {
                    "id": "test",
                    "name": "Fixture profile",
                    "active": True,
                    "handles": {},
                    "hashtags": "",
                }
            ]
        if p == "/api/sources":
            return [
                source("film", "Park conversation", True, True),
                source("song", "Soundtrack demo", True, False),
            ]
        if p == "/api/restyle/motion-presets":
            return [
                {
                    "id": "paper",
                    "name": "Cut-paper animation",
                    "description": "Layered cut-paper shapes",
                    "default_prompt": "Paper characters in a miniature world",
                },
                {"id": "clay", "name": "Claymation", "description": "Plasticine characters"},
            ]
        if p == "/api/restyle/presets":
            return [
                {"id": "paper", "name": "Paper frame effect"},
                {"id": "original", "name": "Original frame"},
            ]
        if p == "/api/cinema/readiness":
            return {
                "hardware": {"name": "Test GPU", "vram_gb": 6},
                "cloud": {"saved": keys["saved"], "setup_url": "https://example.org/account"},
                "engines": [engine("motion", "wan-vace-1.3b"), engine("music", "wan21_t2v_1_3b")]
                + [engine(k, "higgsfield-kling-flash", True) for k in ("motion", "music")],
            }
        if p == "/api/cinema/higgsfield":
            keys["saved"] = cmd == "PUT"
            return {"saved": keys["saved"]}
        if p == "/api/cinema/downloads":
            if cmd == "GET":
                return {"jobs": downloads}
            downloads[:] = [
                {
                    "id": "dl1",
                    "model": body["model"],
                    "state": "done",
                    "bytes": 100,
                    "total": 100,
                    "message": "Fixture files installed",
                }
            ]
            return {"id": "dl1", "state": "queued"}
        if p == "/api/restyle/renders":
            if cmd == "GET":
                return renders
            renders[:] = [
                {
                    **body,
                    "id": "result",
                    "kind": "video",
                    "title": "Test scene",
                    "state": "failed",
                    "progress": 45,
                    "error": "Local save interrupted",
                    "start": 0,
                    "end": 5,
                }
            ]
            return renders[0]
        if p == "/api/restyle/renders/result/resume":
            assert body.get("cloud_confirmed")
            renders[0].update(state="done", error="", progress=100)
            return renders[0]
        if p.endswith("/music-videos"):
            if cmd == "GET":
                return plans
            proj = {
                **body,
                "id": "demo",
                "source_title": "Soundtrack demo",
                "duration": 18.4,
                "fps": 24,
                "bpm": 90,
                "progress": 0,
                "state": "draft",
                "error": "",
                "revision": 1,
                "shots": [
                    {
                        "id": "a",
                        "index": 1,
                        "start": 0,
                        "end": 3.2,
                        "state": "pending",
                        "prompt": "A park at dawn",
                        "seed": 2,
                    },
                    {
                        "id": "b",
                        "index": 2,
                        "start": 3.2,
                        "end": 7.2,
                        "state": "pending",
                        "prompt": "Dancer turns",
                        "seed": 3,
                    },
                ],
                "cloud_billable_seconds": 8,
                "remaining_shots": 2,
            }
            plans[:] = [proj]
            return proj
        if "/music-videos/demo" in p:
            proj = plans[0]
            if cmd == "PATCH":
                assert body["revision"] == proj["revision"]
                proj["revision"] += 1
                for s in body["shots"]:
                    next(x for x in proj["shots"] if x["id"] == s["id"])["prompt"] = s["prompt"]
                proj.update({k: body[k] for k in ("title", "engine")})
                return proj
            if p.endswith("/render"):
                if body.get("shot_id"):
                    next(x for x in proj["shots"] if x["id"] == body["shot_id"])["state"] = "done"
                    proj["remaining_shots"] -= 1
                    proj["cloud_billable_seconds"] -= 4
                else:
                    proj["state"] = "done"
                return proj
            if p.endswith("/vault"):
                return {"clip_id": "fixture", "export_id": "fixture"}
            return proj
        return []

    def handle_api(self):
        try:
            result = self.endpoint()
            data = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_POST = do_PUT = do_DELETE = do_PATCH = handle_api

    def do_GET(self):
        if self.path.startswith("/api/"):
            self.handle_api()
        else:
            if not self.path.startswith("/assets/"):
                self.path = "/index.html"
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                super().do_GET()


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
origin = f"http://127.0.0.1:{server.server_port}"
edge = Path(os.environ["PROGRAMFILES(X86)"]) / "Microsoft/Edge/Application/msedge.exe"
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
temp = Path(tempfile.mkdtemp(prefix="ac-cinema-browser-"))
proc = subprocess.Popen(
    [
        str(edge),
        "--headless",
        "--disable-gpu",
        "--disable-extensions",
        "--no-first-run",
        "--user-data-dir=" + str(temp),
        "--remote-debugging-port=" + str(port),
        "about:blank",
    ],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
try:
    for _ in range(100):
        try:
            tab = next(
                x
                for x in json.load(
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=1)
                )
                if x["type"] == "page"
            )
            break
        except (OSError, StopIteration):
            time.sleep(0.12)
    with connect(tab["webSocketDebuggerUrl"]) as socket_:
        serial = 0

        def call(m, p):
            global serial
            serial += 1
            socket_.send(json.dumps({"id": serial, "method": m, "params": p}))
            while True:
                r = json.loads(socket_.recv(timeout=7))
                if r.get("id") == serial:
                    if "error" in r:
                        raise AssertionError(r)
                    return r["result"]

        def js(s):
            r = call(
                "Runtime.evaluate", {"expression": s, "returnByValue": True, "awaitPromise": True}
            )
            if "exceptionDetails" in r:
                raise AssertionError(r["exceptionDetails"].get("exception", r["exceptionDetails"]))
            return r["result"].get("value")

        def wait(q):
            for _ in range(80):
                if js(q):
                    return
                time.sleep(0.1)
            raise AssertionError((q, js("document.body.innerText.slice(-2000)")))

        def see(t):
            wait("document.body.innerText.includes(" + json.dumps(t) + ")")

        def b(t):
            return (
                "Array.from(document.querySelectorAll('button')).find(e=>e.offsetWidth>0&&e.textContent.trim()==="
                + json.dumps(t)
                + ")"
            )

        def click(t):
            js(b(t) + ".click()")

        def field(label):
            return (
                "Array.from(document.querySelectorAll('label')).filter(e=>e.offsetWidth>0).find(e=>e.textContent.trim().startsWith("
                + json.dumps(label)
                + ")).querySelector('input,select,textarea')"
            )

        def setfield(label, value):
            js(
                (
                    "(e=>{const type=e.constructor.prototype;Object.getOwnPropertyDescrip"
                    "tor(type,'value').set.call(e,"
                )
                + json.dumps(value)
                + (
                    ");e.dispatchEvent(new Event(e.tagName==='SELECT'?'change':'input',{b"
                    "ubbles:true}))})("
                )
                + field(label)
                + ")"
            )

        def goto(path):
            call("Page.navigate", {"url": origin + path})

        def width(w):
            call(
                "Emulation.setDeviceMetricsOverride",
                {"width": w, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )

        width(1280)
        goto("/new?mode=video")
        see("Test GPU")
        see("Recreate a scene")
        assert not js("document.body.innerText.includes('Paper frame effect')")
        wait("Array.from(" + field("Source video") + ".options).some(o=>o.value==='film')")
        setfield("Source video", "film")
        see("Start (seconds)")
        wait(b("Generate scene") + ".disabled")
        assert js("document.body.innerText.includes('6 GB VRAM')")
        js(
            "Array.from(document.querySelectorAll('summary')).find(e=>e.textContent=="
            "='Install model files').click()"
        )
        setfield("ComfyUI models folder", r"C:\test\ComfyUI\models")
        assert not any(p == "/api/cinema/downloads" for _, p, _ in events)
        js(
            "Array.from(document.querySelectorAll('button')).find(e=>e.textContent.in"
            "cludes('Download model files')).click()"
        )
        see("Fixture files installed")
        assert any(
            body.get("model") == "wan-vace-1.3b"
            for _, p, body in events
            if p == "/api/cinema/downloads"
        )
        setfield("Video model", "higgsfield-kling-flash")
        see("Connect Higgsfield")
        setfield("API credentials", "synthetic:synthetic")
        click("Save key")
        see("Ready to generate")
        wait("!" + b("Review paid render") + ".disabled")
        click("Review paid render")
        see("approximately")
        assert not any(p == "/api/restyle/renders" and m == "POST" for m, p, _ in events)
        see("5.0 seconds of muted footage")
        click("Cancel")
        click("Review paid render")
        click("Confirm paid render")
        see("Test scene")
        assert any(
            body.get("model") == "higgsfield-kling-flash"
            and body.get("cloud_confirmed")
            and body["engine"] == "motion"
            for _, path, body in events
            if path == "/api/restyle/renders"
        )
        click("Review paid resume")
        see("saved provider receipts")
        assert not any(p.endswith("/result/resume") for _, p, _ in events)
        click("Confirm paid render")
        see("Download MP4")
        assert any(
            p.endswith("/result/resume") and body.get("cloud_confirmed") for _, p, body in events
        )
        click("Frame effects")
        see("Apply frame effects")
        assert js("document.body.innerText.includes('Local frame effects')")
        goto("/new?mode=music")
        see("Test GPU")
        wait("Array.from(" + field("Song") + ".options).some(o=>o.value==='song')")
        setfield("Song", "song")
        setfield("Video concept", "Plasticine dancer walking through a miniature city.")
        click("Create storyboard")
        see("Shot list")
        wait(b("Generate music video") + ".disabled")
        setfield("Shot prompt", "Dancer opens a tiny door.")
        setfield("Video model", "higgsfield-kling-flash")
        click("Save storyboard")
        see("Storyboard saved.")
        click("Review paid shot")
        see("description for shot 1")
        see("4 estimated billable seconds")
        assert not any(p.endswith("/render") for _, p, _ in events)
        click("Confirm paid render")
        wait("""document.querySelector('video[aria-label="Preview shot 1"]')!==null""")
        assert any(
            body.get("shot_id") == "a" and body.get("cloud_confirmed")
            for _, p, body in events
            if p.endswith("/demo/render")
        )
        click("Review paid render")
        see("1 remaining shot")
        see("4 estimated billable seconds")
        click("Confirm paid render")
        see("Download music video")
        click("Save to clip library")
        see("Open clip library")
        assert plans[0]["shots"][0]["prompt"] == "Dancer opens a tiny door."
        assert any(
            p.endswith("/demo/render") and body.get("cloud_confirmed") for _, p, body in events
        )
        width(390)
        for label in ("Music video", "Scene animation"):
            if label == "Scene animation":
                goto("/new?mode=video")
                see("Recreate a scene")
            wait("document.documentElement.scrollWidth <= window.innerWidth+1")
        print(
            "PASS: model preflight, explicit model download, hidden filters, "
            "spending review + cancel, receipt-based resume, masked key, 5s muted "
            "scene, offline storyboard, edited prompt saved and persisted, single "
            "shot and remaining-music cloud consent, vault handoff, mobile width."
        )
finally:
    proc.terminate()
    proc.wait(timeout=8)
    server.shutdown()
    shutil.rmtree(temp, ignore_errors=True)
