"""Account-linked desktop worker; tokens never enter render files or subprocesses.

The browser explicitly connects a signed-in session on the loopback application.
This worker then pulls ONLY jobs assigned to that account and device. The API
issues bounded, object-scoped media tickets and validates the completion receipt.
The desktop never receives a database password or a Supabase server key.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx

from . import paths
from .pipeline.acceleration import hardware_report

PUBLIC_CONFIG = Path(__file__).parent / "assets" / "workspace.json"
MAX_RESULT_BYTES = 2 * 1024**2


def trusted_origin(value: str, *, allow_local: bool = False) -> str:
    u = urlsplit(value)
    local = allow_local and u.scheme == "http" and u.hostname in {"127.0.0.1", "localhost", "::1"}
    if (
        not (u.scheme == "https" or local)
        or not u.hostname
        or u.username
        or u.password
        or u.query
        or u.fragment
        or u.path not in {"", "/"}
    ):
        raise ValueError("The desktop workspace connection is not configured.")
    return value.rstrip("/")


def public_config() -> dict[str, str]:
    data = {}
    if PUBLIC_CONFIG.exists():
        data = json.loads(PUBLIC_CONFIG.read_text(encoding="utf-8"))
    values = {
        "api_origin": os.getenv("AUTOCLIP_API_ORIGIN") or data.get("api_origin", ""),
        "supabase_url": os.getenv("SUPABASE_URL") or data.get("supabase_url", ""),
        "publishable_key": os.getenv("SUPABASE_PUBLISHABLE_KEY") or data.get("publishable_key", ""),
        "website_url": os.getenv("AUTOCLIP_WEBSITE_URL")
        or data.get("website_url", "https://autoclip.bolt.host"),
    }
    for name in ("api_origin", "supabase_url", "website_url"):
        values[name] = trusted_origin(values[name], allow_local=name == "api_origin")
    key = values["publishable_key"]
    if not key or len(key) > 2048:
        raise ValueError("The desktop public sign-in configuration is missing.")
    if not key.startswith("sb_publishable_"):
        try:
            payload = key.split(".")[1]
            role = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["role"]
        except (ValueError, IndexError, KeyError, TypeError):
            role = None
        if role != "anon":
            raise ValueError("Use only a Supabase publishable key in the desktop configuration.")
    return values


def device_identity(api_origin: str, user_id: str, *, renew: bool = False) -> str:
    """Persist a non-secret device ID, separately for each account/server pair."""
    file = paths.root() / "connected-devices.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    try:
        records = json.loads(file.read_text(encoding="utf-8"))
        if not isinstance(records, dict):
            records = {}
    except (OSError, ValueError):
        records = {}
    key = api_origin + "/" + user_id
    if renew:
        records.pop(key, None)
    try:
        return str(UUID(records[key]))
    except (KeyError, ValueError, TypeError):
        records[key] = str(uuid4())
        temp = file.with_suffix(".tmp")
        temp.write_text(json.dumps(records), encoding="utf-8")
        temp.replace(file)
        return records[key]


def terminate_render(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
    else:
        # The child can own FFmpeg children, so stopping just Python is insufficient.
        subprocess.run(
            ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


class Companion:
    def __init__(self):
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._config: dict[str, str] = {}
        self._worker_token = ""
        self._epoch = 0
        self._user_id = ""
        self._device_id = ""
        self._hardware = "auto"
        self._error = ""
        self._job_id = ""
        self._last_contact = 0.0

    def status(self) -> dict:
        try:
            cfg = public_config()
            configured = True
        except (ValueError, OSError):
            cfg = {"website_url": "https://autoclip.bolt.host"}
            configured = False
        with self._lock:
            return {
                "configured": configured,
                "connected": bool(
                    self._thread and self._thread.is_alive() and not self._stop.is_set()
                ),
                "device_id": self._device_id or None,
                "user_id": self._user_id or None,
                "name": platform.node()[:80] or "My computer",
                "hardware": hardware_report(),
                "selected_hardware": self._hardware,
                "error": self._error,
                "job_id": self._job_id or None,
                "last_contact": self._last_contact or None,
                "website_url": cfg["website_url"],
            }

    def connect(self, access: str, hardware: str) -> dict:
        with self._lock:
            epoch = self._epoch
        cfg = public_config()
        capabilities = hardware_report()
        if not capabilities["cpu_available"]:
            raise ValueError("Install FFmpeg and ffprobe before connecting this computer.")
        if hardware == "gpu" and not capabilities["gpu_available"]:
            raise ValueError("No working hardware video encoder was found. Choose Auto or CPU.")
        with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as client:
            response = client.get(
                cfg["supabase_url"] + "/auth/v1/user",
                headers={
                    "apikey": cfg["publishable_key"],
                    "Authorization": "Bearer " + access,
                },
            )
            if response.status_code != 200:
                raise ValueError("Sign in again before connecting your computer.")
            user_id = str(UUID(response.json()["id"]))
        with self._lock:
            if epoch != self._epoch:
                raise ValueError("The connection was canceled.")
            if self._thread and self._thread.is_alive():
                if self._stop.is_set():
                    raise ValueError("The previous connection is closing. Try again in a moment.")
                if user_id != self._user_id:
                    raise ValueError("Disconnect the current account before connecting another.")
                self._hardware = hardware
                return self.status()
            self._config = cfg
            self._user_id = user_id
            self._hardware = hardware
            self._device_id = device_identity(cfg["api_origin"], user_id)
            self._error = ""
            self._stop.clear()
            try:
                self._register(access)
            except Exception:
                self._worker_token = ""
                raise
            if self._stop.is_set():
                self._worker_token = ""
                raise ValueError("The connection was canceled.")
            self._thread = threading.Thread(
                target=self._run, name="autoclip-companion", daemon=True
            )
            self._thread.start()
        return self.status()

    def _request(self, method: str, path: str, body: dict | None = None):
        if self._stop.is_set() or not self._worker_token:
            raise ValueError("The desktop connection is closed.")
        with httpx.Client(timeout=25, follow_redirects=False, trust_env=False) as client:
            response = client.request(
                method,
                self._config["api_origin"] + path,
                json=body,
                headers={"Authorization": "Bearer " + self._worker_token},
            )
            response.raise_for_status()
            if self._stop.is_set():
                raise ValueError("The desktop connection is closed.")
            self._last_contact = time.time()
            return response.json() if response.status_code != 204 else {}

    def _register(self, access: str):
        # User authorization is used once to obtain a revocable, device-scoped
        # credential. Only the browser refreshes its Supabase session afterwards.
        with httpx.Client(timeout=25, follow_redirects=False, trust_env=False) as client:
            body = {
                "id": self._device_id,
                "name": platform.node()[:80] or "My computer",
                "platform": platform.system().lower(),
                "hardware": hardware_report(),
                "rotate_token": True,
            }
            response = client.post(
                self._config["api_origin"] + "/v1/compute/devices",
                headers={"Authorization": "Bearer " + access},
                json=body,
            )
            if response.status_code == 404 and not self._stop.is_set():
                # A user may revoke a device from the website. A deliberate new
                # connection creates a new identity; it never unrevokes the old key.
                self._device_id = device_identity(
                    self._config["api_origin"], self._user_id, renew=True
                )
                body["id"] = self._device_id
                response = client.post(
                    self._config["api_origin"] + "/v1/compute/devices",
                    headers={"Authorization": "Bearer " + access},
                    json=body,
                )
            response.raise_for_status()
            value = response.json()
        if str(UUID(value["device_id"])) != self._device_id:
            raise ValueError("The workspace returned an unexpected device.")
        token = value.get("worker_token", "")
        if not isinstance(token, str) or not token.startswith("acdevice_") or len(token) < 40:
            raise ValueError("The workspace did not authorize this computer.")
        if self._stop.is_set():
            raise ValueError("The connection was canceled.")
        self._worker_token = token

    def _run(self):
        last_register = time.monotonic()
        try:
            while not self._stop.is_set():
                try:
                    if time.monotonic() - last_register > 45:
                        self._request("POST", f"/v1/compute/devices/{self._device_id}/ping", {})
                        last_register = time.monotonic()
                    answer = self._request(
                        "POST", f"/v1/compute/devices/{self._device_id}/claim", {}
                    )
                    if answer.get("job_id") and not self._stop.is_set():
                        self._execute(answer)
                    self._error = ""
                except httpx.HTTPStatusError as exc:
                    self._error = "The workspace connection needs attention. Reconnect to continue."
                    if exc.response.status_code in {401, 403}:
                        break
                except Exception:
                    self._error = "Cannot reach the workspace. Retrying while this app stays open."
                self._stop.wait(5)
        finally:
            with self._lock:
                self._worker_token = ""
                self._job_id = ""

    def _execute(self, lease: dict):
        if self._stop.is_set():
            return
        job_id = str(UUID(lease["job_id"]))
        manifest = lease["input"]
        if manifest.get("operation") not in {"clip", "podcast", "podcast-session", "music-video"}:
            raise ValueError("Only editing jobs can run on a linked computer.")
        if str(UUID(manifest["job_id"])) != job_id:
            raise ValueError("The local job identity does not match its assignment.")
        base = f"/v1/compute/devices/{self._device_id}/jobs/{job_id}"
        token = {"lease_token": lease["lease_token"]}
        deadline = max(1, min(int(manifest.get("max_runtime_seconds", 3600)), 6 * 3600))
        self._job_id = job_id
        result = None
        failure = "The local edit did not complete. Try the source again."
        with tempfile.TemporaryDirectory(prefix="autoclip-local-") as temp:
            folder = Path(temp)
            request = folder / "request.json"
            request.write_text(json.dumps(manifest), encoding="utf-8")
            hardware = manifest.get("hardware", self._hardware)
            if hardware not in {"auto", "cpu", "gpu"}:
                hardware = "cpu"
            env = {
                **os.environ,
                "AUTOCLIP_HOME": str(folder / "studio"),
                "SUPABASE_URL": self._config["supabase_url"],
                "AUTOCLIP_COMPUTE_HARDWARE": hardware,
                "PODCAST_WHISPER_MODEL": os.getenv("PODCAST_WHISPER_MODEL", "small"),
                "AUTOCLIP_WORKER_DIALOGUE_MODE": "transcript",
            }
            # Decoder/render children use only their object-scoped signed tickets.
            # Never forward deployment or provider credentials into native codecs.
            for secret in (
                "DATABASE_URL",
                "SUPABASE_SERVER_KEY",
                "SUPABASE_SERVICE_ROLE_KEY",
                "CREDENTIAL_KEK",
                "RUNPOD_API_KEY",
                "STRIPE_API_KEY",
                "STRIPE_WEBHOOK_SECRET",
                "OPENAI_API_KEY",
                "ANTHROPIC_API_KEY",
                "GEMINI_API_KEY",
                "HIGGSFIELD_KEY",
                "AUTOCLIP_WORKER_SPEECH_PROVIDER",
            ):
                env.pop(secret, None)
            if hardware == "cpu":
                env["PODCAST_WHISPER_DEVICE"] = "cpu"
                env["PODCAST_WHISPER_COMPUTE"] = "int8"
            else:
                from .system import report

                gpu = report().gpu
                env["PODCAST_WHISPER_DEVICE"] = gpu.device
                env["PODCAST_WHISPER_COMPUTE"] = gpu.compute_type
            with self._lock:
                if self._stop.is_set():
                    return
                proc = subprocess.Popen(
                    [sys.executable, "-m", "cloud.worker.handler", "--render", str(folder)],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=(os.name == "posix"),
                )
                self._process = proc
            started = last_beat = time.monotonic()
            last_success = last_beat
            try:
                while proc.poll() is None:
                    now = time.monotonic()
                    if self._stop.is_set() or now - started > deadline:
                        terminate_render(proc)
                        failure = "Local processing stopped or reached its time limit."
                        break
                    if now - last_beat >= 30:
                        try:
                            self._request("POST", base + "/heartbeat", token)
                            last_success = now
                        except Exception:
                            if now - last_success > min(
                                120, int(lease.get("lease_seconds", 300)) / 2
                            ):
                                terminate_render(proc)
                                failure = "The workspace connection was lost during the edit."
                                break
                        last_beat = now
                    self._stop.wait(1)
                output = folder / "result.json"
                if (
                    proc.returncode == 0
                    and output.is_file()
                    and output.stat().st_size <= MAX_RESULT_BYTES
                ):
                    result = json.loads(output.read_text(encoding="utf-8"))
            finally:
                terminate_render(proc)
                self._process = None
        action = "/complete" if isinstance(result, dict) and "error" not in result else "/fail"
        body = {**token, **({"result": result} if action == "/complete" else {"error": failure})}
        # A lost acknowledgement must not rerender/reupload the media. Retry the
        # same lease receipt; completion is idempotent on the server.
        for attempt in range(4):
            try:
                self._request("POST", base + action, body)
                self._job_id = ""
                return
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {401, 403, 404, 409}:
                    raise
            except httpx.RequestError:
                pass
            if self._stop.wait(min(2**attempt, 8)):
                break
        self._job_id = ""
        raise ValueError("The local result could not be confirmed by the workspace.")

    def disconnect(self) -> dict:
        self._stop.set()
        with self._lock:
            self._epoch += 1
        if self._process:
            terminate_render(self._process)
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=3)
        with self._lock:
            self._worker_token = ""
        return self.status()


companion = Companion()
