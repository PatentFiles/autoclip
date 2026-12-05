"""Optional image-to-image generation using a user's existing local ComfyUI install."""

from __future__ import annotations

import contextlib
import secrets
import time
from collections.abc import Callable
from io import BytesIO

import httpx
from PIL import Image

# Probe only loopback. Desktop and standalone ComfyUI commonly use different ports.
ADDRESSES = ("http://127.0.0.1:8188", "http://127.0.0.1:8000")


def checkpoints(client: httpx.Client) -> list[str]:
    response = client.get("/object_info/CheckpointLoaderSimple")
    response.raise_for_status()
    names = response.json()["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    return [name for name in names if isinstance(name, str)] if isinstance(names, list) else []


def discover() -> tuple[str, list[str]]:
    for address in ADDRESSES:
        try:
            with httpx.Client(base_url=address, timeout=2, trust_env=False) as client:
                return address, checkpoints(client)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
            continue
    raise ValueError("ComfyUI is offline. Open it on this computer on port 8188 or 8000.")


def models() -> list[str]:
    return discover()[1]


def workflow(
    filename: str,
    model: str,
    prompt: str,
    *,
    seed: int | None = None,
    denoise: float = 0.28,
    steps: int = 20,
) -> dict:
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    return {
        "1": node("CheckpointLoaderSimple", ckpt_name=model),
        "2": node("LoadImage", image=filename),
        "3": node("VAEEncode", pixels=["2", 0], vae=["1", 2]),
        "4": node("CLIPTextEncode", text=prompt, clip=["1", 1]),
        "5": node(
            "CLIPTextEncode", text="distorted features, text, artificial logos", clip=["1", 1]
        ),
        "6": node(
            "KSampler",
            model=["1", 0],
            positive=["4", 0],
            negative=["5", 0],
            latent_image=["3", 0],
            seed=secrets.randbits(53) if seed is None else seed,
            steps=steps,
            cfg=6.5,
            sampler_name="euler",
            scheduler="normal",
            denoise=denoise,
        ),
        "7": node("VAEDecode", samples=["6", 0], vae=["1", 2]),
        "8": node("PreviewImage", images=["7", 0]),
    }


def generate(
    frame: Image.Image,
    model: str,
    prompt: str,
    *,
    seed: int | None = None,
    denoise: float = 0.28,
    steps: int = 20,
    cancelled: Callable[[], bool] | None = None,
) -> Image.Image:
    "Keep the selected frame's composition. Only an explicitly requested render reaches ComfyUI."
    target = frame.size
    ratio = min(1, 1024 / max(target))
    small = frame.resize(
        tuple(max(8, int(n * ratio / 8) * 8) for n in target), Image.Resampling.LANCZOS
    )
    buf = BytesIO()
    small.save(buf, format="PNG")
    address, available = discover()
    with httpx.Client(base_url=address, timeout=20, trust_env=False) as client:
        if model not in available:
            raise ValueError("Choose an installed SD 1.5 or SDXL checkpoint.")
        name = "autoclip-" + secrets.token_hex(12) + ".png"
        image = client.post(
            "/upload/image",
            files={"image": (name, buf.getvalue(), "image/png")},
            data={"type": "temp", "subfolder": "autoclip"},
        )
        image.raise_for_status()
        uploaded = image.json()
        image_ref = f"{uploaded['subfolder']}/{uploaded['name']} [temp]"
        reply = client.post(
            "/prompt",
            json={
                "prompt": workflow(
                    image_ref, model, prompt, seed=seed, denoise=denoise, steps=steps
                )
            },
        )
        if reply.is_error:
            raise ValueError("ComfyUI declined the workflow. Choose an SD 1.5 or SDXL checkpoint.")
        job = reply.json()["prompt_id"]
        deadline = time.monotonic() + 480
        while time.monotonic() < deadline:
            if cancelled and cancelled():
                # Remove only this queue entry. A currently running GPU prompt may
                # finish its last keyframe; never interrupt unrelated ComfyUI work.
                with contextlib.suppress(httpx.HTTPError):
                    client.post("/queue", json={"delete": [job]})
                raise InterruptedError("Render cancelled.")
            history = client.get(f"/history/{job}")
            history.raise_for_status()
            entry = history.json().get(job)
            if entry:
                if entry.get("status", {}).get("status_str") == "error":
                    errors = [
                        data
                        for event, data in entry["status"].get("messages", [])
                        if event == "execution_error" and isinstance(data, dict)
                    ]
                    issue = str(errors[-1].get("exception_message", ""))[:300] if errors else ""
                    raise ValueError(
                        (
                            "ComfyUI could not render the frame. Check checkpoint compatibility "
                            "and GPU "
                            "memory."
                        )
                        + (f" {issue}" if issue else "")
                    )
                outputs = entry.get("outputs", {}).get("8", {}).get("images", [])
                if outputs:
                    info = outputs[0]
                    result = client.get(
                        "/view", params={k: info[k] for k in ("filename", "subfolder", "type")}
                    )
                    result.raise_for_status()
                    with Image.open(BytesIO(result.content)) as rendered:
                        return rendered.convert("RGB").resize(target, Image.Resampling.LANCZOS)
            time.sleep(1)
    raise ValueError("The local generation exceeded eight minutes. Check ComfyUI's queue.")
