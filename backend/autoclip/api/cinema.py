"""Desktop render readiness, physical GPU information and explicit model setup."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, SecretStr

from .. import config
from ..pipeline import cinema_cloud, cinema_models

router = APIRouter(prefix="/api/cinema", tags=["video generation"])
WAN21 = "https://github.com/Wan-Video/Wan2.1"
WAN22 = "https://github.com/Wan-Video/Wan2.2"
COMFY_VACE = "https://docs.comfy.org/tutorials/video/wan/vace"
COMFY_WAN22 = "https://docs.comfy.org/tutorials/video/wan/wan2_2"
COMFY_WAN21 = "https://comfyanonymous.github.io/ComfyUI_examples/wan/"
INSTALL_URL = "https://www.comfy.org/download"
CLOUD_SETUP = "https://open.higgsfield.ai/api-keys"
PRESETS = {
    "wan-vace-1.3b": (
        "Wan VACE 1.3B",
        None,
        (
            "480p source-guided redraw. A GeForce RTX 3060 12 GB is an example "
            "starting point for testing with "
            "offloading."
        ),
        (
            "ComfyUI publishes no fixed VRAM minimum for VACE. The 12 GB figure is "
            "a planning estimate. Actual usage depends on the shot and "
            "offloading."
        ),
        COMFY_VACE,
    ),
    "wan-vace-14b": (
        "Wan VACE 14B",
        None,
        (
            "Higher-detail redraw. A 24–32 GB-class GPU with model offloading is a "
            "practical test "
            "target."
        ),
        (
            "No fixed VACE minimum is published. The FP16 diffusion file alone is "
            "34.7 GB on disk. Even a 32 GB card can need "
            "offloading."
        ),
        COMFY_VACE,
    ),
    "wan21_t2v_1_3b": (
        "Wan 2.1 T2V 1.3B",
        8.19,
        (
            "Wan reports 8.19 GB VRAM for its 480p text-to-video workflow. An RTX "
            "3060 12 GB gives additional "
            "headroom."
        ),
        (
            "The upstream reference is for Wan’s own inference code. Free memory, "
            "frames and offloading affect the result in "
            "ComfyUI."
        ),
        COMFY_WAN21,
    ),
    "wan22_ti2v_5b": (
        "Wan 2.2 TI2V 5B",
        8,
        (
            "ComfyUI expects its native offloaded 5B workflow to fit an 8 GB GPU. "
            "Wan’s own reference command calls for 24 "
            "GB."
        ),
        (
            "The 8 GB target relies on system RAM and offloading. A 24 GB-class "
            "card is a stronger starting point for longer music "
            "videos."
        ),
        COMFY_WAN22,
    ),
}
_lock = threading.Lock()
_cache = None
_EXPIRY = 6


def cmd(args):
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def ram_total():
    try:
        if platform.system() == "Windows":

            class Memory(ctypes.Structure):
                _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                    (n, ctypes.c_uint64)
                    for n in (
                        "total",
                        "free",
                        "page",
                        "free_page",
                        "virtual",
                        "free_virtual",
                        "unused",
                    )
                ]

            m = Memory()
            m.length = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                return round(m.total / 2**30, 1)
        elif platform.system() == "Darwin":
            return round(int(cmd(["sysctl", "-n", "hw.memsize"])) / 2**30, 1)
        else:
            return round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1)
    except (ValueError, OSError, AttributeError):
        pass
    return None


def local_hardware(stats=None):
    adapters = []
    smi = shutil.which("nvidia-smi")
    if smi:
        listing = cmd(
            [smi, "--query-gpu=name,memory.total,memory.free", "--format=csv,noheader,nounits"]
        )
        for line in listing.splitlines():
            try:
                name, total, free = line.rsplit(",", 2)
                adapters.append(
                    {
                        "name": name.strip(),
                        "vram_gb": round(float(total) / 1024, 2),
                        "free_gb": round(float(free) / 1024, 2),
                        "type": "cuda",
                    }
                )
            except (ValueError, TypeError):
                continue
    system = platform.system()
    ram = ram_total()
    if not adapters and system == "Darwin":
        model = cmd(["sysctl", "-n", "machdep.cpu.brand_string"])
        if "Apple" in model:
            adapters.append({"name": model, "type": "mps", "vram_gb": None, "free_gb": None})
    if not adapters and system == "Windows":
        label = cmd(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                (
                    "(Get-CimInstance Win32_VideoController | Select-Object "
                    "-ExpandProperty Name) -join ', "
                    "'"
                ),
            ]
        )
        if label:
            adapters.append({"name": label, "type": "display", "vram_gb": None, "free_gb": None})
    active = None
    for device in (stats or {}).get("devices", []):
        typ = device.get("type", "")
        name = device.get("name", "")
        if name:
            active = {
                "name": name,
                "type": typ,
                "vram_gb": round(device["vram_total"] / 2**30, 2)
                if device.get("vram_total") and typ not in ("cpu", "mps")
                else None,
                "free_gb": round(device["vram_free"] / 2**30, 2)
                if device.get("vram_free") and typ not in ("cpu", "mps")
                else None,
            }
            break
    fallback = {
        "name": "GPU information unavailable",
        "vram_gb": None,
        "free_gb": None,
        "type": "unknown",
    }
    selected = active or (adapters[0] if adapters else fallback)
    return {
        **selected,
        "adapters": adapters,
        "ram_gb": ram,
        "unified_memory": selected["type"] == "mps",
        "comfy_device": active is not None,
    }


def system_stats():
    # The default desktop server may itself occupy port 8000. Check for a Comfy
    # system response before treating a listener as a GPU worker.
    with httpx.Client(trust_env=False, timeout=httpx.Timeout(2.0, connect=0.45)) as client:
        for port in (8188, 8000):
            try:
                data = client.get(f"http://127.0.0.1:{port}/system_stats").json()
                if (
                    isinstance(data, dict)
                    and isinstance(data.get("devices"), list)
                    and isinstance(data.get("system"), dict)
                ):
                    return data
            except (httpx.HTTPError, ValueError):
                pass
    return None


def _probe(model):
    if model.startswith("wan-vace"):
        from ..pipeline.cinema_motion import probe_engine
    else:
        from ..pipeline.music_diffusion import probe_engine
    try:
        return probe_engine(model)
    except Exception:
        return {"ready": False, "error": "Could not read the video engine's node and weight list."}


def make_status():
    stats = system_stats()
    hardware = local_hardware(stats)
    if stats:
        with ThreadPoolExecutor(max_workers=4) as pool:
            probes = dict(zip(PRESETS, pool.map(_probe, PRESETS), strict=True))
    else:
        probes = {}
    engines = []
    for model, (name, reference, requirement, note, url) in PRESETS.items():
        observed = probes.get(model, {})
        missing = observed.get("missing", [])
        issues = observed.get("issues", []) or []
        ready = bool(
            observed.get("ready")
            and hardware["comfy_device"]
            and hardware["type"] not in ("cpu", "unknown", "display")
        )
        if not stats:
            reason = "Start ComfyUI locally on port 8188, install these model files, then refresh."
        elif not hardware["comfy_device"] or hardware["type"] == "cpu":
            reason = (
                "ComfyUI is reporting a CPU backend. Enable GPU acceleration and restart ComfyUI."
            )
        elif not ready:
            reason = (
                observed.get("error")
                or "; ".join(map(str, issues))
                or (
                    "Missing " + ", ".join(missing)
                    if missing
                    else "Check the required weights and update ComfyUI."
                )
            )
        else:
            reason = "ComfyUI reports the required model files and nodes."
        low = (
            reference is not None
            and hardware["vram_gb"] is not None
            and hardware["vram_gb"] < reference
        )
        if low:
            reason += f" This GPU is below the published {reference:g} GB reference configuration."
        assets = [a.public() for a in cinema_models.MODELS[model]]
        for kind in ("motion", "music") if model.startswith("wan-vace") else ("music",):
            engines.append(
                {
                    "id": model,
                    "name": name,
                    "kind": kind,
                    "hosted": False,
                    "ready": ready,
                    "requirements": requirement,
                    "reason": reason,
                    "sizing_note": note,
                    "reference_vram_gb": reference,
                    "below_reference": low,
                    "setup_url": url,
                    "official_sources": [url, WAN22 if "wan22" in model else WAN21],
                    "setup_steps": [
                        (
                            "Install current ComfyUI with GPU support on this computer. Start it "
                            "on loopback port "
                            "8188."
                        ),
                        (
                            "Select your ComfyUI models folder below to install the verified files,"
                            " or place each linked file in its named "
                            "subfolder."
                        ),
                        (
                            "Refresh the node/model list in ComfyUI, then refresh readiness. Try a "
                            "single shot before a full "
                            "sequence."
                        ),
                    ],
                    "assets": assets,
                    "examples_url": "https://ali-vilab.github.io/VACE-Page/"
                    if model.startswith("wan-vace")
                    else (WAN22 if "wan22" in model else WAN21),
                    "models": [a["filename"] for a in assets],
                    "download_bytes": sum(a["bytes"] for a in assets),
                }
            )
    saved = bool(cinema_cloud.credentials())
    for kind, route, rate in (("motion", "video-edit", 0.126), ("music", "text-to-video", 0.094)):
        guide = f"https://open.higgsfield.ai/models/kling-video/v4.0-flash/{route}/playground"
        engines.append(
            {
                "id": cinema_cloud.MODEL,
                "kind": kind,
                "name": "Kling 4.0 Flash · Higgsfield",
                "hosted": True,
                "ready": saved,
                ("requirements"): (
                    "Higgsfield API credentials and API credits. No local GPU requirement."
                ),
                ("reason"): (
                    "API key saved. Account access and available credit are checked by the "
                    "provider when you "
                    "submit."
                )
                if saved
                else "Save your Higgsfield API key to enable paid generation.",
                "sizing_note": "Current reference rates in USD. Provider pricing may change.",
                "price_per_second": rate,
                "setup_url": CLOUD_SETUP,
                "official_sources": [guide],
                "setup_steps": [
                    "Create a Higgsfield API key with billing enabled.",
                    "Save the key on this computer and review the estimate before each render.",
                ],
                "models": [],
                "assets": [],
                "download_bytes": 0,
            }
        )
    return {
        "hardware": hardware,
        "engines": engines,
        "cloud": {"saved": saved, "setup_url": CLOUD_SETUP},
        "comfy_installer_url": INSTALL_URL,
        "comfy_online": bool(stats),
    }


def clear():
    global _cache
    with _lock:
        _cache = None


@router.get("/readiness")
def readiness(refresh: bool = False):
    global _cache
    with _lock:
        if refresh or not _cache or time.monotonic() - _cache[0] > _EXPIRY:
            _cache = (time.monotonic(), make_status())
        return _cache[1]


def require_engine(kind, model):
    entry = next(
        (e for e in readiness()["engines"] if e["kind"] == kind and e["id"] == model), None
    )
    if not entry:
        raise HTTPException(422, "Choose a supported generator for this workflow.")
    if not entry["ready"]:
        raise HTTPException(409, entry["reason"] + " " + entry["requirements"])
    return entry


class CloudKey(BaseModel):
    credentials: SecretStr


@router.put("/higgsfield")
def save_cloud(body: CloudKey):
    value = body.credentials.get_secret_value().strip()
    if (
        len(value) > 1024
        or value.count(":") != 1
        or not all(value.split(":"))
        or any(ch.isspace() or ord(ch) < 33 for ch in value)
    ):
        raise HTTPException(422, "Enter the API key ID and secret joined by a colon.")
    # The credential is private to the local operating-system account. Never put a
    # paid-provider key in a scene manifest, JSON settings file, or browser state.
    kr = config._keyring()
    if kr is None:
        raise HTTPException(
            503, "Unlock the operating-system credential store before saving your API key."
        )
    try:
        kr.set_password(config.KEYRING_SERVICE, cinema_cloud.KEY_NAME, value)
    except Exception:
        raise HTTPException(
            503, "The operating-system credential store could not save the API key."
        ) from None
    clear()
    return {"saved": True}


@router.delete("/higgsfield")
def remove_cloud():
    config.delete_secret(cinema_cloud.KEY_NAME)
    clear()
    return {"saved": bool(cinema_cloud.credentials())}


class Download(BaseModel):
    model: str = Field(max_length=45)
    models_dir: str = Field(min_length=1, max_length=1500)


@router.get("/downloads")
def downloads():
    return cinema_models.listing()


@router.post("/downloads", status_code=202)
def start_download(body: Download):
    return cinema_models.start(body.model, body.models_dir)


@router.post("/downloads/{jid}/cancel")
def cancel_download(jid: str):
    return cinema_models.cancel(jid)
