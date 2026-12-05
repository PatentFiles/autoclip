"""Verified, optional ComfyUI model sets. The desktop installer ships only the manifest."""

from __future__ import annotations

import hashlib
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx
from fastapi import HTTPException

V21 = (
    "Comfy-Org/Wan_2.1_ComfyUI_repackaged/resolve/"
    "d6258323e18f14c60d37899da97ca555f3118259/"
    "split_files"
)
V22 = (
    "Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/"
    "5df3a4a3ed0628002308022198249dbbbd045d09/"
    "split_files"
)


@dataclass(frozen=True)
class Asset:
    role: str
    folder: str
    filename: str
    bytes: int
    sha: str
    repo: str = V21

    @property
    def url(self):
        return f"https://huggingface.co/{self.repo}/{self.folder}/{self.filename}"

    def public(self):
        return {
            "role": self.role,
            "folder": self.folder,
            "filename": self.filename,
            "bytes": self.bytes,
            "url": self.url,
        }


TEXT = Asset(
    "Text encoder",
    "text_encoders",
    "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
    6735906897,
    "c3355d30191f1f066b26d93fba017ae9809dce6c627dda5f6a66eaa651204f68",
)
VAE1 = Asset(
    "Video decoder",
    "vae",
    "wan_2.1_vae.safetensors",
    253815318,
    "2fc39d31359a4b0a64f55876d8ff7fa8d780956ae2cb13463b0223e15148976b",
)
VAE2 = Asset(
    "Video decoder",
    "vae",
    "wan2.2_vae.safetensors",
    1409400960,
    "e40321bd36b9709991dae2530eb4ac303dd168276980d3e9bc4b6e2b75fed156",
    V22,
)
MODELS = {
    "wan-vace-1.3b": (
        Asset(
            "Motion model",
            "diffusion_models",
            "wan2.1_vace_1.3B_fp16.safetensors",
            4309519800,
            "640ccc0577e6a5d4bb15cd91b11b699ef914fc55f126c5a1c544e152130784f2",
        ),
        TEXT,
        VAE1,
    ),
    "wan-vace-14b": (
        Asset(
            "Motion model",
            "diffusion_models",
            "wan2.1_vace_14B_fp16.safetensors",
            34675323640,
            "f202a5c59b8a91ada1862c46a038214f1f7f216c61ec8350d25f69b919da4307",
        ),
        TEXT,
        VAE1,
    ),
    "wan21_t2v_1_3b": (
        Asset(
            "Video model",
            "diffusion_models",
            "wan2.1_t2v_1.3B_fp16.safetensors",
            2838303560,
            "be531024cd9018cb5b48c40cfbb6a6191645b1c792eb8bf4f8c1c6e10f924dc5",
        ),
        TEXT,
        VAE1,
    ),
    "wan22_ti2v_5b": (
        Asset(
            "Video model",
            "diffusion_models",
            "wan2.2_ti2v_5B_fp16.safetensors",
            9999658848,
            "456f901338bd9eadbded3828b819109a9b68e8a525ca5cf8d0049a69fcfeca1e",
            V22,
        ),
        TEXT,
        VAE2,
    ),
}
_pool = ThreadPoolExecutor(1, thread_name_prefix="cinema-model-download")
_lock = threading.RLock()
_jobs = {}
_stops = {}


def listing():
    with _lock:
        return {"jobs": [v.copy() for v in reversed(list(_jobs.values()))][:40]}


def update(jid, **fields):
    with _lock:
        _jobs[jid].update(fields)


def check_stop(stop):
    if stop.is_set():
        raise InterruptedError("Download paused. Start the same model install to resume.")


def checksum(file, stop):
    digest = hashlib.sha256()
    with file.open("rb") as source:
        while chunk := source.read(4 * 1024**2):
            check_stop(stop)
            digest.update(chunk)
    return digest.hexdigest()


def install_one(asset, root, *, stop, progress, client):
    directory = root / asset.folder
    directory.mkdir(exist_ok=True)
    file = directory / asset.filename
    part = directory / ("." + asset.filename + ".autoclip-part")
    if directory.resolve().parent != root or file.is_symlink() or part.is_symlink():
        raise ValueError("Choose a models directory with ordinary model subfolders.")
    if file.exists():
        if file.stat().st_size == asset.bytes and checksum(file, stop) == asset.sha:
            progress(asset.bytes)
            return
        raise ValueError(
            f"An existing {asset.filename} differs from the published file. "
            "Move it aside to install this version."
        )
    start = part.stat().st_size if part.exists() else 0
    if start > asset.bytes:
        raise ValueError(
            f"Partial file for {asset.filename} is larger than expected. "
            "Remove the .autoclip-part file."
        )
    if start < asset.bytes:
        if shutil.disk_usage(directory).free < asset.bytes - start + 16 * 1024**2:
            raise ValueError("Insufficient disk space for " + asset.filename)
        headers = {"Range": f"bytes={start}-"} if start else {}
        with client.stream("GET", asset.url, headers=headers) as response:
            response.raise_for_status()
            if (
                start
                and response.status_code == 206
                and not response.headers.get("Content-Range", "").startswith(f"bytes {start}-")
            ):
                raise ValueError("The download server returned an incorrect resume range.")
            if response.status_code != 206:
                start = 0
            n = start
            progress(n)
            with part.open("ab" if start else "wb") as out:
                for chunk in response.iter_bytes(1024**2):
                    check_stop(stop)
                    n += len(chunk)
                    if n > asset.bytes:
                        raise ValueError("The downloaded model exceeds the published size.")
                    out.write(chunk)
                    progress(n)
    if part.stat().st_size != asset.bytes:
        raise ValueError("Incomplete model download. Start the same install to resume.")
    if checksum(part, stop) != asset.sha:
        # This temporary file is owned by AutoClip. Keeping corrupt bytes breaks retry.
        part.unlink()
        raise ValueError("The model checksum did not match. Start the install again.")
    check_stop(stop)
    part.replace(file)


def _work(jid, model, root, stop):
    done = 0
    try:
        update(jid, state="running")
        remaining = 0
        for a in MODELS[model]:
            dest = root / a.folder / a.filename
            part = dest.with_name("." + a.filename + ".autoclip-part")
            if not dest.is_file():
                remaining += max(0, a.bytes - (part.stat().st_size if part.is_file() else 0))
        if shutil.disk_usage(root).free < remaining + 16 * 1024**2:
            raise ValueError(
                f"The remaining files need {remaining / 1e9:.1f} GB. "
                "Choose a models folder with enough free space."
            )
        with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(80, connect=12)) as client:
            for a in MODELS[model]:
                check_stop(stop)
                update(jid, message="Checking and installing " + a.filename)
                install_one(
                    a,
                    root,
                    stop=stop,
                    progress=lambda n, completed=done: update(jid, bytes=completed + n),
                    client=client,
                )
                done += a.bytes
        update(
            jid,
            state="done",
            message=(
                "Model files verified. Refresh the model list in ComfyUI, then check "
                "readiness "
                "here."
            ),
        )
    except InterruptedError as e:
        update(jid, state="cancelled", message=str(e))
    except (httpx.HTTPError, OSError, ValueError) as e:
        message = (
            str(e)
            if isinstance(e, ValueError)
            else (
                "Download interrupted. Check your connection, folder permissions, and "
                "disk space, then "
                "resume."
            )
        )
        update(jid, state="failed", message=message)
    except Exception:
        update(
            jid,
            state="failed",
            message="The model install stopped unexpectedly. Resume it to retry.",
        )
    finally:
        with _lock:
            _stops.pop(jid, None)


def start(model, models_dir):
    if model not in MODELS:
        raise HTTPException(422, "Choose a local model to install.")
    p = Path(models_dir.strip()).expanduser()
    if not p.is_absolute() or p.name.lower() != "models" or not p.is_dir():
        raise HTTPException(
            422, "Choose the existing, absolute path to your ComfyUI models folder."
        )
    root = p.resolve()
    with _lock:
        for j in _jobs.values():
            if (
                j["state"] in ("queued", "running")
                and j["model"] == model
                and j["folder"] == str(root)
            ):
                return j.copy()
        jid = uuid.uuid4().hex
        stop = threading.Event()
        _stops[jid] = stop
        _jobs[jid] = {
            "id": jid,
            "model": model,
            "folder": str(root),
            "state": "queued",
            "bytes": 0,
            "total": sum(a.bytes for a in MODELS[model]),
            "message": "Waiting to install model files.",
        }
        _pool.submit(_work, jid, model, root, stop)
        return _jobs[jid].copy()


def cancel(jid):
    with _lock:
        if jid not in _jobs:
            raise HTTPException(404, "Model download not found.")
        if jid in _stops:
            _stops[jid].set()
        return {"id": jid, "state": _jobs[jid]["state"]}


def stop_downloads():
    with _lock:
        for event in _stops.values():
            event.set()
