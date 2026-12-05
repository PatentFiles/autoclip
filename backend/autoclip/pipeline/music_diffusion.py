"""Native ComfyUI Wan text-to-video graphs, based on the upstream Wan examples."""

from __future__ import annotations

import contextlib
import math
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from .ffmpeg import ffmpeg_path
from .local_cover import ADDRESSES

ENGINES = {
    "wan21_t2v_1_3b": (
        "wan2.1_t2v_1.3B_fp16.safetensors",
        "wan_2.1_vae.safetensors",
        "EmptyHunyuanLatentVideo",
        16,
        "https://comfyanonymous.github.io/ComfyUI_examples/wan/",
    ),
    "wan22_ti2v_5b": (
        "wan2.2_ti2v_5B_fp16.safetensors",
        "wan2.2_vae.safetensors",
        "Wan22ImageToVideoLatent",
        24,
        "https://comfyanonymous.github.io/ComfyUI_examples/wan22/",
    ),
}
ENCODER = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
NEGATIVE = (
    "frozen single image, static slideshow, jitter, unintended morphing, "
    "blurred detail, broken anatomy, subtitles, "
    "watermark"
)


def model_name(nodes, loader, field, expected):
    raw = nodes.get(loader, {}).get("input", {}).get("required", {}).get(field, [])
    options = raw[0] if raw else []
    if options == "COMBO" and len(raw) > 1:
        options = raw[1].get("options", [])
    return next(
        (
            s
            for s in options
            if isinstance(s, str)
            and s.replace("\\", "/").rsplit("/", 1)[-1].casefold() == expected.casefold()
        ),
        "",
    )


def probe_engine(engine):
    diffusion, vae, latent, _, url = ENGINES[engine]
    result = {
        "ready": False,
        "engine": engine,
        "issues": [],
        "models": {},
        "docs_url": url,
        "base_url": "",
    }
    for address in ADDRESSES:
        try:
            with httpx.Client(base_url=address, timeout=5, trust_env=False) as client:
                response = client.get("/object_info")
                response.raise_for_status()
                nodes = response.json()
            if not isinstance(nodes, dict) or "KSampler" not in nodes:
                continue
        except (httpx.HTTPError, ValueError):
            continue
        missing = [
            node
            for node in (
                "UNETLoader",
                "CLIPLoader",
                "VAELoader",
                latent,
                "KSampler",
                "CLIPTextEncode",
                "ModelSamplingSD3",
                "VAEDecode",
                "SaveWEBM",
            )
            if node not in nodes
        ]
        issues = ["Update ComfyUI to install these nodes: " + ", ".join(missing)] if missing else []
        models = {}
        for key, loader, field, filename, folder in (
            ("diffusion", "UNETLoader", "unet_name", diffusion, "diffusion_models"),
            ("encoder", "CLIPLoader", "clip_name", ENCODER, "text_encoders"),
            ("vae", "VAELoader", "vae_name", vae, "vae"),
        ):
            models[key] = model_name(nodes, loader, field, filename)
            if not models[key]:
                issues.append(f"Install {filename} in ComfyUI/models/{folder}.")
        result.update(ready=not issues, issues=issues, models=models, base_url=address)
        return result
    result["issues"] = ["Start ComfyUI on this computer on port 8188, then refresh."]
    return result


def graph(engine, models, prompt, seed, width, height, duration):
    _, _, latent, fps, _ = ENGINES[engine]
    # Wan's temporal VAE represents 4n+1 frames. Trim the surplus locally after generation.
    frames = 4 * max(1, math.ceil((math.ceil(duration * fps) - 1) / 4)) + 1

    def node(name, **inputs):
        return {"class_type": name, "inputs": inputs}

    latent_input = {"width": width, "height": height, "length": frames, "batch_size": 1}
    if engine == "wan22_ti2v_5b":
        latent_input["vae"] = ["3", 0]
    return {
        "1": node("UNETLoader", unet_name=models["diffusion"], weight_dtype="default"),
        "2": node("CLIPLoader", clip_name=models["encoder"], type="wan", device="default"),
        "3": node("VAELoader", vae_name=models["vae"]),
        "4": node("CLIPTextEncode", text=prompt, clip=["2", 0]),
        "5": node("CLIPTextEncode", text=NEGATIVE, clip=["2", 0]),
        "6": node(latent, **latent_input),
        "7": node("ModelSamplingSD3", model=["1", 0], shift=8.0),
        "8": node(
            "KSampler",
            model=["7", 0],
            seed=seed,
            steps=30,
            cfg=6.0 if fps == 16 else 5.0,
            sampler_name="uni_pc",
            scheduler="simple",
            positive=["4", 0],
            negative=["5", 0],
            latent_image=["6", 0],
            denoise=1.0,
        ),
        "9": node("VAEDecode", samples=["8", 0], vae=["3", 0]),
        "10": node(
            "SaveWEBM",
            images=["9", 0],
            filename_prefix="autoclip-music/" + uuid.uuid4().hex,
            codec="vp9",
            fps=float(fps),
            crf=16.0,
        ),
    }


def execute(client, workflow, target, progress, cancelled):
    response = client.post("/prompt", json={"prompt": workflow, "client_id": uuid.uuid4().hex})
    if response.is_error:
        raise ValueError(f"ComfyUI declined the video workflow: {response.text[:380]}")
    task = response.json()["prompt_id"]
    progress(0.05)
    deadline = time.monotonic() + 12 * 3600
    while time.monotonic() < deadline:
        if cancelled():
            # Delete this queued prompt only. A running external task may finish its sample.
            with contextlib.suppress(httpx.HTTPError):
                client.post("/queue", json={"delete": [task]})
            raise InterruptedError("Music video render cancelled.")
        response = client.get("/history/" + task)
        response.raise_for_status()
        record = response.json().get(task)
        if record:
            status = record.get("status", {})
            if status.get("status_str") == "error":
                messages = [
                    str(d.get("exception_message", ""))
                    for name, d in status.get("messages", [])
                    if name in {"execution_error", "execution_interrupted"} and isinstance(d, dict)
                ]
                raise ValueError(
                    "ComfyUI could not generate this shot. "
                    + (" ".join(messages)[:450] or "Check the ComfyUI console.")
                )
            media = record.get("outputs", {}).get("10", {})
            files = [
                r
                for rows in media.values()
                if isinstance(rows, list)
                for r in rows
                if isinstance(r, dict)
                and str(r.get("filename", "")).lower().endswith((".webm", ".mp4", ".mkv"))
            ]
            if files:
                info = files[0]
                with client.stream(
                    "GET",
                    "/view",
                    params={k: info[k] for k in ("filename", "subfolder", "type") if k in info},
                ) as reply:
                    reply.raise_for_status()
                    with target.open("wb") as out:
                        for block in reply.iter_bytes(1024 * 1024):
                            if cancelled():
                                raise InterruptedError("Music video render cancelled.")
                            out.write(block)
                progress(0.9)
                return
            if status.get("completed"):
                raise ValueError("ComfyUI finished the graph without a video output.")
        time.sleep(1)
    raise ValueError(
        "The shot exceeded the local generation timeout. Review the ComfyUI queue before resuming."
    )


def generate_shot(output, *, prompt, model, duration, width, height, seed, progress, cancelled):
    from .cinema_runtime import acquire_local

    ready = probe_engine(model)
    if not ready["ready"]:
        raise ValueError(" ".join(ready["issues"]))
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        raw = Path(temp) / "generated.webm"
        with (
            acquire_local(cancelled),
            httpx.Client(base_url=ready["base_url"], timeout=60, trust_env=False) as client,
        ):
            execute(
                client,
                graph(model, ready["models"], prompt, seed, width, height, duration),
                raw,
                progress,
                cancelled,
            )
        if cancelled():
            raise InterruptedError("Music video render cancelled.")
        # The storyboard performs its final crop and encode exactly once. A
        # WebM request lets it reuse the original ComfyUI output losslessly.
        if output.suffix.lower() == ".webm":
            raw.replace(output)
            return output
        # Generation may yield extra frames to satisfy the 4n+1 latent grid.
        subprocess.run(
            [
                ffmpeg_path(),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(raw),
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                "fps=24,setsar=1",
                "-frames:v",
                str(round(duration * 24)),
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-pix_fmt",
                "yuv420p",
                str(output),
            ],
            check=True,
            capture_output=True,
        )
    return output
