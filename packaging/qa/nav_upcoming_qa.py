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


home = Path(tempfile.mkdtemp(prefix="autoclip-sponsor-ui-"))
http_port = free_port()
origin = f"http://127.0.0.1:{http_port}"
server = subprocess.Popen(
    [
        sys.executable,
        str(Path(__file__).with_name("sponsor_review_qa.py")),
        "server",
        str(http_port),
    ],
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

        def visible_label(label):
            return "document.querySelector('[aria-label=\"" + label + ", coming soon\"]')"

        def key(k, code, virtual):
            for phase in ("keyDown", "keyUp"):
                call(
                    "Input.dispatchKeyEvent",
                    {"type": phase, "key": k, "code": code, "windowsVirtualKeyCode": virtual},
                )

        for size in (1280, 390):
            width(size)
            goto("/new")
            for label in (
                "Sign in",
                "Credits",
                "Upgrade",
                "Activity",
                "Refer a friend",
                "Analytics",
            ):
                sel = visible_label(label)
                wait("Boolean(" + sel + ")")
                wait(sel + ".offsetWidth>0")
                geom = js(
                    (
                        "(e=>{const r=e.getBoundingClientRect();return "
                        "[r.x+r.width/2,r.y+r.height/2]} )("
                    )
                    + sel
                    + ")"
                )
                # Exercise genuine pointer input and dismiss via pointer leave.
                call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": size - 10, "y": 851})
                call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": geom[0], "y": geom[1]})
                tip = "document.getElementById(" + sel + ".getAttribute('aria-describedby'))"
                wait(tip + "?.textContent===" + json.dumps(label + "Coming soon"))
                assert js(
                    (
                        "(e=>{const r=e.getBoundingClientRect();return "
                        "r.left>=0&&r.right<=innerWidth+1&&r.top>=0&&r.bottom<=innerHeigh"
                        "t+1})("
                    )
                    + tip
                    + ")"
                )
                call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": size - 12, "y": 855})
                wait("!" + tip)
                # Reach the same target by actual tab navigation, then activate and dismiss.
                js(sel + ".focus()")
                key("Tab", "Tab", 9)
                call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyDown",
                        "key": "Tab",
                        "code": "Tab",
                        "modifiers": 8,
                        "windowsVirtualKeyCode": 9,
                    },
                )
                call(
                    "Input.dispatchKeyEvent",
                    {
                        "type": "keyUp",
                        "key": "Tab",
                        "code": "Tab",
                        "modifiers": 8,
                        "windowsVirtualKeyCode": 9,
                    },
                )
                wait("document.activeElement===" + sel)
                wait(tip + "?.textContent===" + json.dumps(label + "Coming soon"))
                key("Enter", "Enter", 13)
                assert js("location.pathname") == "/new" and not js(
                    "Boolean(document.querySelector('[role=dialog]'))"
                )
                key("Escape", "Escape", 27)
                wait("!" + tip)
                js("document.activeElement.blur()")
            campaign = "document.querySelector('a[aria-label=\"Clipping campaigns\"]')"
            assert js(campaign + ".getAttribute('href')") == "/rewards"
            assert js(campaign + ".querySelector('path').getAttribute('d').includes('M3 9v6')")
            assert js(visible_label("Refer a friend") + ".querySelector('rect')!==null")
            js(campaign + ".click()")
            wait("location.pathname==='/rewards'")
            wait("document.querySelector('a[aria-current=page]').getAttribute('href')==='/rewards'")
            drop = "document.querySelector('a[aria-label=Dropbox]')"
            js(drop + ".click()")
            wait("location.pathname==='/dropbox'")
            wait("document.querySelector('h1')?.textContent==='Dropbox'")
            wait("document.documentElement.scrollWidth<=innerWidth+1")
            print(
                "PASS",
                size,
                (
                    "actual hover + Tab tooltips, accessible names, disabled activation, "
                    "Escape, dedicated campaign/gift icons, working campaigns/Dropbox "
                    "routes and unclipped layout."
                ),
            )
finally:
    proc.terminate()
    proc.wait(timeout=10)
    server.terminate()
    server.wait(timeout=10)
    shutil.rmtree(temp, ignore_errors=True)
    shutil.rmtree(home, ignore_errors=True)
