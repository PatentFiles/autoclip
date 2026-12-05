"""Run the sponsor review flow in an isolated Windows browser against the real API."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


if __name__ == "__main__" and sys.argv[1:] and sys.argv[1] == "server":
    import uvicorn
    from autoclip import db, paths
    from autoclip.api import api_router, podcasts
    from autoclip.pipeline import transcribe
    from autoclip.pipeline.ffmpeg import ffmpeg_path
    from autoclip.pipeline.transcript import Segment, Transcript
    from fastapi import FastAPI
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.datastructures import UploadFile

    assert Path(os.environ["AUTOCLIP_HOME"]).parent.name.startswith("autoclip-sponsor-ui-")
    db.init()
    paths.ensure_layout()
    ep = podcasts.create("default", podcasts.NewEpisode(title="Sponsor review test"))["id"]
    file = paths.root() / "recording.wav"
    subprocess.run(
        [
            ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=380:duration=8",
            str(file),
        ],
        check=True,
    )
    with file.open("rb") as src:
        podcasts.upload("default", ep, UploadFile(src, filename="QA.wav"))
    transcribe.transcribe = lambda *args, **kwargs: Transcript(
        segments=[Segment("A word from our sponsor.", 2, 3), Segment("Back to the show.", 6, 7)]
    )
    static = Path(os.environ.get("AUTOCLIP_QA_STATIC", Path("backend/autoclip/static"))).resolve()
    from autoclip.app import lifespan

    api = FastAPI(lifespan=lifespan)
    api.include_router(api_router)
    api.mount("/assets", StaticFiles(directory=static / "assets"))

    @api.get("/api/health")
    def health():
        return {"status": "ok"}

    @api.get("/{path:path}")
    def page(path: str):
        return FileResponse(static / "index.html")

    uvicorn.run(api, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
    raise SystemExit

home = Path(tempfile.mkdtemp(prefix="autoclip-sponsor-ui-"))
http_port = free_port()
origin = f"http://127.0.0.1:{http_port}"
server = subprocess.Popen(
    [sys.executable, __file__, "server", str(http_port)],
    env={
        **os.environ,
        "AUTOCLIP_HOME": str(home / "data"),
        "AUTOCLIP_NO_WORKER": "1",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
    },
)
for _ in range(100):
    if server.poll() is not None:
        raise RuntimeError("Fixture failed to start.")
    try:
        urllib.request.urlopen(origin + "/api/health", timeout=1).close()
        break
    except OSError:
        time.sleep(0.1)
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
                (
                    "Array.from(document.querySelectorAll('.sponsor-panel "
                    "label')).filter(e=>e.offsetWidth>0).find(e=>e.textContent.trim().sta"
                    "rtsWith("
                )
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
        goto("/new?mode=podcast")
        see("Sponsor review test")
        see("Sponsor protection")
        js("document.querySelector('.sponsor-panel summary').click()")
        wait("!" + b("Find spoken sponsor cues") + ".disabled")
        click("Find spoken sponsor cues")
        wait("Boolean(" + b("Review cue") + ")")
        wait(b("Render episode") + ".disabled")
        click("Review cue")
        setfield("Sponsor name", "Fixture partner")
        assert js(field("Start") + ".value") == "2"
        assert js(field("End") + ".value") == "6"
        click("Protect read")
        see("Fixture partner")
        wait("!" + b("Render episode") + ".disabled")
        click("Review / edit")
        setfield("End", "7")
        click("Save read")
        goto("/new?mode=podcast")
        see("Sponsor protection · 1 protected")
        js("document.querySelector('.sponsor-panel summary').click()")
        see("0:07.00")
        width(390)
        wait("document.documentElement.scrollWidth <= window.innerWidth+1")
        click("Remove read")
        wait("Boolean(" + b("Review cue") + ")")
        wait(b("Render episode") + ".disabled")
        click("Dismiss")
        wait("!" + b("Render episode") + ".disabled")
        print(
            "PASS: reviewed synced sponsor cues, marked exact ranges, edited and "
            "reopened saved boundaries, guarded pending reads, dismissed a false "
            "positive, 390px layout."
        )
finally:
    proc.terminate()
    proc.wait(timeout=10)
    server.terminate()
    server.wait(timeout=10)
    shutil.rmtree(temp, ignore_errors=True)
    shutil.rmtree(home, ignore_errors=True)
