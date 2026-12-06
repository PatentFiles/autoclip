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


def read_url(url):
    for _ in range(90):
        try:
            with urllib.request.urlopen(url, timeout=0.5) as reply:
                return json.load(reply)
        except OSError:
            time.sleep(0.14)
    raise RuntimeError(f"Timed out opening {url}")


repo = Path.cwd()
if len(sys.argv) > 1 and sys.argv[1] == "server":
    import uvicorn
    from autoclip import db, paths
    from autoclip.api import google, publishing, rewards, social
    from autoclip.app import app
    from autoclip.db import store
    from autoclip.db.models import Clip, Export, Job, Source

    assert "qa-" in os.environ["AUTOCLIP_HOME"] and os.environ["AUTOCLIP_NO_WORKER"] == "1"
    db.init()
    paths.ensure_layout()
    movie = Path(os.environ["AUTOCLIP_HOME"]) / "fixture.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:d=2",
            "-c:v",
            "libx264",
            str(movie),
        ],
        check=True,
    )
    store.create_source(
        Source(
            "source",
            "upload",
            str(movie),
            title="Rehearsal footage",
            has_video=True,
            width=320,
            height=180,
            fps=25,
            duration_s=2,
        )
    )
    store.create_job(Job("project", "source", status="done"))
    store.create_job(Job("failed", "source", status="failed", error="Fixture failure"))
    store.replace_clips("project", [Clip("one", "project", 0, 1.5, title="Walk on stage")])
    store.create_export(Export("render", "one", str(movie)))
    google.list_connections = lambda pid: [
        {"id": "yt", "service": "youtube", "label": "Fixture channel", "remote_id": "UCtest"}
    ]
    social.bound_channels = lambda pid: []
    publishing.save_draft(
        publishing.Draft(
            ids=["one"],
            exports={"one": "render"},
            assignments={"one": ["default:google:yt"]},
            options={"default:google:yt": {"privacy": "private", "made_for_kids": False}},
        ),
        "default",
    )
    rewards.create_campaign(
        "default",
        rewards.Brief(
            name="Show launch",
            url="https://contentrewards.com/c/demo",
            platforms=["youtube"],
            application_required=True,
        ),
    )
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]), log_level="warning")
    raise SystemExit
tmp = Path(tempfile.mkdtemp(prefix="autoclip-qa-layout-"))
server_port, browser_port = free_port(), free_port()
origin = f"http://127.0.0.1:{server_port}"
server = subprocess.Popen(
    [sys.executable, __file__, "server", str(server_port)],
    env={
        **os.environ,
        "AUTOCLIP_HOME": str(tmp / "home"),
        "AUTOCLIP_NO_WORKER": "1",
        "PYTHONPATH": str(repo / "backend"),
    },
)
browser = None
try:
    read_url(origin + "/api/health")
    edge = Path(os.environ["PROGRAMFILES(X86)"]) / "Microsoft/Edge/Application/msedge.exe"
    browser = subprocess.Popen(
        [
            str(edge),
            "--headless",
            "--disable-extensions",
            "--disable-gpu",
            "--no-first-run",
            "--user-data-dir=" + str(tmp / "edge"),
            "--remote-debugging-port=" + str(browser_port),
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    tab = next(
        t for t in read_url(f"http://127.0.0.1:{browser_port}/json/list") if t["type"] == "page"
    )
    with connect(tab["webSocketDebuggerUrl"]) as ws:
        serial = 0

        def command(method, params):
            global serial
            serial += 1
            ws.send(json.dumps({"id": serial, "method": method, "params": params}))
            while True:
                ret = json.loads(ws.recv(timeout=8))
                if ret.get("id") == serial:
                    if "error" in ret:
                        raise AssertionError(ret)
                    return ret["result"]

        def evaluate(expr):
            r = command(
                "Runtime.evaluate",
                {"expression": expr, "returnByValue": True, "awaitPromise": True},
            )
            if "exceptionDetails" in r:
                raise AssertionError(r["exceptionDetails"].get("text"))
            return r["result"].get("value")

        def wait(expr):
            for _ in range(65):
                if evaluate(expr):
                    return
                time.sleep(0.15)
            raise AssertionError("Failed: " + expr)

        def visit(route, text):
            command("Page.navigate", {"url": origin + route})
            wait("document.body?.innerText.includes(" + json.dumps(text) + ")")

        def button(title):
            return (
                "Array.from(document.querySelectorAll('button')).find(b=>b.textContent.trim()==="
                + json.dumps(title)
                + ")"
            )

        for width in (1280, 390):
            command(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": 900, "deviceScaleFactor": 1, "mobile": False},
            )
            for path, expected in [
                ("/new", "Saved YouTube page"),
                ("/projects", "Rehearsal footage"),
                ("/library", "Walk on stage"),
                ("/upload", "Walk on stage"),
                ("/profiles", "Profiles & connections"),
                ("/drive", "Google Drive"),
                ("/dropbox", "Dropbox"),
                ("/monitoring", "Clip production"),
                ("/rewards", "Saved campaigns"),
                ("/settings", "Settings"),
                ("/new?mode=podcast", "Podcast sessions"),
                ("/new?mode=music", "Plan a music video"),
                ("/new?mode=video", "Recreate a scene"),
                ("/library?view=duplicates", "Scan vault"),
            ]:
                visit(path, expected)
                overflow = evaluate("document.documentElement.scrollWidth - window.innerWidth")
                if overflow > 1:
                    print(
                        "Overflowing elements",
                        path,
                        width,
                        evaluate(
                            "Array.from(document.querySelectorAll('main "
                            "*')).filter(e=>e.getBoundingClientRect().right>innerWidt"
                            "h+1&&e.offsetWidth).slice(0,12).map(e=>[e.tagName,e.clas"
                            "sName,Math.round(e.getBoundingClientRect().right)])"
                        ),
                    )
                    raise AssertionError((path, width, overflow))
                if path in ["/new", "/projects", "/library"]:
                    wait(
                        "Array.from(document.querySelectorAll('main "
                        "img')).some(e=>e.complete&&e.naturalWidth>0)"
                    )
                if path == "/upload":
                    distances = evaluate(
                        "(()=>{const a=[...document.querySelectorAll('.studio-page > "
                        "section')].slice(0,3).map(x=>x.getBoundingClientRect());retu"
                        "rn a.slice(1).map((v,i)=>v.top-a[i].bottom)})()"
                    )
                    assert len(distances) == 2 and min(distances) >= 16, distances
            print(
                "PASS: fourteen routes fit at",
                width,
                "px; real thumbnails and queue section gaps verified.",
            )
        visit("/new", "Saved YouTube page")
        evaluate("document.getElementById('mode-clips').focus()")
        command(
            "Input.dispatchKeyEvent",
            {
                "type": "keyDown",
                "key": "ArrowRight",
                "code": "ArrowRight",
                "windowsVirtualKeyCode": 39,
            },
        )
        wait(
            "document.getElementById('mode-podcast')?.getAttribute('aria-selected')=="
            "='true' && document.activeElement.id==='mode-podcast'"
        )
        evaluate("document.getElementById('mode-video').click()")
        wait("document.body.innerText.includes('Recreate a scene')")
        # Dedicated Thumbnail mode was intentionally removed. Thumbnails now
        # belong to clips, podcasts, scenes and music video projects.
        assert evaluate("!document.getElementById('mode-thumbnail')")
        visit("/new?mode=thumbnail", "New project")
        wait("document.getElementById('mode-clips')?.getAttribute('aria-selected')==='true'")
        assert evaluate("document.querySelectorAll('[role=tabpanel]:not([hidden])').length") == 1
        visit("/rewards", "Show launch")
        evaluate(button("Manage applications") + ".click()")
        wait("document.body.innerText.includes('Publishing account')")
        assert evaluate(
            "Array.from(document.querySelectorAll('select')).some(s=>Array.from(s.options).some(o=>o.value==='default:google:yt'))"
        )
        visit("/library?view=duplicates", "Scan vault")
        evaluate(button("Scan vault") + ".click()")
        wait("document.body.innerText.includes('Last scan')")
        print(
            "PASS: keyboard tabs, single visible panel, campaign account chooser, real vault scan."
        )
        visit("/new", "Saved YouTube page")
        evaluate(
            "(()=>{const sel=[...document.querySelectorAll('select')].find(s=>[...s.o"
            "ptions].some(o=>o.value==='add'));sel.value='add';sel.dispatchEvent(new "
            "Event('change',{bubbles:true}))})()"
        )
        wait("document.body.innerText.includes('YouTube channel videos')")
        visit("/library", "Walk on stage")
        evaluate("document.querySelector('a.library-poster').click()")
        wait("!!document.querySelector('dialog.ac-editor-modal[open]')")
        print("PASS: channel picker modal and direct library-to-editor link.")
        visit("/upload", "Walk on stage")
        wait("!" + button("Post now…") + ".disabled")
        evaluate(button("Post now…") + ".click()")
        wait("document.body.innerText.includes('Review 1 deliveries')")
        evaluate(button("Confirm post now") + ".click()")
        wait("document.body.innerText.includes('Cancel delivery')")
        print(
            "PASS: Post now preview, account selection and confirmed isolated "
            "delivery; outbound publishing disabled."
        )
finally:
    for proc in (browser, server):
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    shutil.rmtree(tmp, ignore_errors=True)
