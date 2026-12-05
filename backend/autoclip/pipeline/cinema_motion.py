"""Regenerate video shots with the local ComfyUI Wan VACE video diffusion model.

The control-video graph follows Comfy-Org's video_wan_vace_14B_v2v template.
Only a temporal edge guide reaches the diffusion conditioning input. The sampler
starts with noise and the model synthesizes the entire sequence. PreviewImage
returns temporary individual frames across both classic and current ComfyUI
versions; encoding here also preserves the exact selected timeline duration.
"""

from __future__ import annotations

import math
import secrets
import subprocess
import tempfile
import time
from contextlib import suppress
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import av
import httpx
from PIL import Image, ImageOps

from .ffmpeg import ffmpeg_path, probe
from .local_cover import ADDRESSES

MODELS = {
    "wan-vace-1.3b": "wan2.1_vace_1.3B_fp16.safetensors",
    "wan-vace-14b": "wan2.1_vace_14B_fp16.safetensors",
}
TEXT_WEIGHTS = ("umt5_xxl_fp8_e4m3fn_scaled.safetensors", "umt5_xxl_fp16.safetensors")
VAE = "wan_2.1_vae.safetensors"
FPS = 16
MAX_SHOT = 5
BASE_NODES = {
    "UNETLoader",
    "CLIPLoader",
    "VAELoader",
    "CLIPTextEncode",
    "ModelSamplingSD3",
    "WanVaceToVideo",
    "KSampler",
    "TrimVideoLatent",
    "VAEDecode",
    "PreviewImage",
    "LoadVideo",
    "GetVideoComponents",
    "Canny",
    "LoadImage",
}
STYLES = {
    "paper": (
        "Cut-paper animation",
        "Layered, articulated paper puppets performing in a physical miniature set.",
        (
            "Rebuild the subjects as articulated cut-paper puppets, crafted from "
            "flat overlapping colored cardstock with cut edges and cast shadows. "
            "Construct the scenery and every prop from cut paper. Animate the "
            "silhouettes, faces and hands coherently in the original "
            "action."
        ),
    ),
    "clay": (
        "Claymation",
        "Sculpted characters and miniature sets with practical lighting.",
        (
            "Recreate the performers and props as hand-sculpted plasticine "
            "miniatures in a tabletop stop-motion film. Molded facial features, "
            "dimensional clay hair and clothing, handbuilt sets, tiny thumbprints, "
            "tangible studio light. Animate the full performance and camera "
            "motion."
        ),
    ),
    "toon": (
        "Hand-drawn cartoon",
        "Expressive drawn characters, ink outlines and painted backgrounds.",
        (
            "Redesign all performers into expressive hand-drawn cartoon "
            "characters. Draw fresh animated poses, strong silhouettes, simple "
            "appealing shapes, expressive mouth animation and a fully painted "
            "background. Maintain coherent character design through the "
            "shot."
        ),
    ),
    "anime": (
        "Anime",
        "Drawn animation with cel shading and cinematic staging.",
        (
            "Animate this shot as an original hand-drawn anime sequence. "
            "Reconstruct the cast with expressive faces and carefully drawn hair, "
            "cel-animated movement, inked motion lines and a richly painted "
            "environment."
        ),
    ),
    "cg": (
        "3D character animation",
        "Sculpted 3D characters, materials and cinematic lighting.",
        (
            "Rebuild this scene as a fully animated 3D feature film with "
            "individually sculpted characters, expressive rigged faces, material "
            "detail, dimensional lighting and physically consistent scenery and "
            "props."
        ),
    ),
    "realism": (
        "Cinematic realism",
        "Photorealistic performances and environments.",
        (
            "Generate a photorealistic live-action motion picture shot with "
            "believable human expression and anatomy, natural material texture, "
            "motivated film lighting, coherent movement and grounded camera "
            "perspective."
        ),
    ),
}


def _checkpoint(choices, allowed):
    """Comfy may list weights under a user-named subfolder; send back its exact path."""
    for name in allowed:
        for value in choices:
            if (
                isinstance(value, str)
                and value.replace("\\", "/").rsplit("/", 1)[-1].casefold() == name.casefold()
            ):
                return value
    return None


def _choices(info, node, field):
    spec = info.get(node, {}).get("input", {}).get("required", {}).get(field, ())
    if spec and isinstance(spec[0], list):
        return spec[0]
    if len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options", [])
    return []


def probe_engine(model):
    if model not in MODELS:
        raise ValueError("Choose an available Wan VACE model.")
    default = {
        "ready": False,
        "model": model,
        "missing": [MODELS[model], TEXT_WEIGHTS[0], VAE],
        "nodes": [],
        "address": None,
        "models": {},
        "error": "Open local ComfyUI on port 8188.",
    }
    for address in ADDRESSES:
        try:
            with httpx.Client(base_url=address, timeout=4, trust_env=False) as client:
                # Keep unrelated services (including AutoClip itself) out of discovery.
                ping = client.get("/object_info/UNETLoader")
                if not ping.is_success or "UNETLoader" not in ping.json():
                    continue
                response = client.get("/object_info")
                response.raise_for_status()
                info = response.json()
                if not isinstance(info, dict):
                    continue
        except (ValueError, httpx.HTTPError):
            continue
        choices = {
            "diffusion": _checkpoint(_choices(info, "UNETLoader", "unet_name"), [MODELS[model]]),
            "text": _checkpoint(_choices(info, "CLIPLoader", "clip_name"), TEXT_WEIGHTS),
            "vae": _checkpoint(_choices(info, "VAELoader", "vae_name"), [VAE]),
        }
        missing = [
            f
            for (k, f) in (("diffusion", MODELS[model]), ("text", TEXT_WEIGHTS[0]), ("vae", VAE))
            if not choices[k]
        ]
        nodes = sorted(BASE_NODES - info.keys())
        ready = not (missing or nodes)
        state = dict(
            default,
            address=address,
            missing=missing,
            nodes=nodes,
            models=choices,
            ready=ready,
            error=""
            if ready
            else "Install the missing Wan files and update ComfyUI for missing core nodes.",
        )
        if ready:
            return state
        default = state
    return default


def composition(prompt, preset):
    if preset not in STYLES:
        raise ValueError("Choose a generation style.")
    style = STYLES[preset][2]
    direction = (prompt or "").strip()
    return style if not direction or direction == style else f"{style}\n{direction}"


def workflow(weights, prompt, width, height, frames, seed, control=None, reference=None):
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    graph = {
        "1": node("UNETLoader", unet_name=weights["diffusion"], weight_dtype="default"),
        "2": node("CLIPLoader", clip_name=weights["text"], type="wan", device="default"),
        "3": node("VAELoader", vae_name=weights["vae"]),
        "4": node("CLIPTextEncode", clip=["2", 0], text=prompt),
        "5": node(
            "CLIPTextEncode",
            clip=["2", 0],
            text=(
                "frozen scene, subtitles, watermarks, illegible text, deformed anatomy,"
                " extra limbs, flicker, inconsistent props, duplicate "
                "characters"
            ),
        ),
        "6": node("ModelSamplingSD3", model=["1", 0], shift=8.0),
        "7": node(
            "WanVaceToVideo",
            positive=["4", 0],
            negative=["5", 0],
            vae=["3", 0],
            width=width,
            height=height,
            length=frames,
            batch_size=1,
            strength=1.0,
        ),
        # Full noise denoising using the base model, independent from optional distilled LoRAs.
        "8": node(
            "KSampler",
            model=["6", 0],
            positive=["7", 0],
            negative=["7", 1],
            latent_image=["7", 2],
            seed=seed,
            steps=30,
            cfg=5.0,
            sampler_name="uni_pc",
            scheduler="simple",
            denoise=1.0,
        ),
        "9": node("TrimVideoLatent", samples=["8", 0], trim_amount=["7", 3]),
        "10": node("VAEDecode", samples=["9", 0], vae=["3", 0]),
        "11": node("PreviewImage", images=["10", 0]),
    }
    if control:
        graph.update(
            {
                "12": node("LoadVideo", file=control),
                "13": node("GetVideoComponents", video=["12", 0]),
                "14": node("Canny", image=["13", 0], low_threshold=0.4, high_threshold=0.8),
            }
        )
        graph["7"]["inputs"]["control_video"] = ["14", 0]
    if reference:
        graph["15"] = node("LoadImage", image=reference)
        graph["7"]["inputs"]["reference_image"] = ["15", 0]
    return graph


def _check(cancelled):
    if cancelled():
        raise InterruptedError("Generation cancelled.")


def _upload(client, file):
    # Use ComfyUI's temporary directory. Only AutoClip's generated/selected input
    # snippet or reference frame is uploaded to the loopback inference service.
    name = "ac-" + secrets.token_hex(12) + file.suffix
    mime = "video/mp4" if file.suffix == ".mp4" else "image/png"
    with file.open("rb") as stream:
        result = client.post(
            "/upload/image",
            files={"image": (name, stream, mime)},
            data={"type": "temp", "subfolder": "autoclip-video"},
        )
    result.raise_for_status()
    saved = result.json()
    if saved.get("type") not in ("input", "temp") or not saved.get("name"):
        raise ValueError("ComfyUI returned an invalid input receipt.")
    folder = (saved.get("subfolder") or "").strip("/")
    return (folder + "/" if folder else "") + saved["name"] + " [" + saved["type"] + "]"


def _cancel_prompt(client, job):
    # Never interrupt a different running job on a shared ComfyUI instance.
    with suppress(httpx.HTTPError):
        client.post("/queue", json={"delete": [job]})
        # Current ComfyUI versions support targeted interrupt by prompt ID.
        # Older versions interrupt everything or ignore IDs, so do not invoke it here.


def _frames_from_comfy(client, graph, cancelled, progress):
    queued = client.post("/prompt", json={"prompt": graph, "client_id": secrets.token_hex(16)})
    if not queued.is_success:
        try:
            message = queued.json().get("error", {})
            message = message.get("message", "") if isinstance(message, dict) else str(message)
        except ValueError:
            message = ""
        raise ValueError(
            "ComfyUI rejected the Wan graph. "
            + (message or "Check your model files and core nodes.")
        )
    job = queued.json()["prompt_id"]
    until = time.monotonic() + 4 * 3600
    try:
        while time.monotonic() < until:
            _check(cancelled)
            reply = client.get(f"/history/{job}")
            reply.raise_for_status()
            history = reply.json().get(job)
            if history:
                status = history.get("status", {})
                if status.get("status_str") == "error":
                    messages = [
                        data.get("exception_message") or data.get("node_type") or event
                        for event, data in status.get("messages", [])
                        if event in ("execution_error", "execution_interrupted")
                        and isinstance(data, dict)
                    ]
                    raise ValueError(
                        "Wan generation failed in ComfyUI. "
                        + str(
                            messages[-1]
                            if messages
                            else "Check the GPU memory and selected weights."
                        )[:400]
                    )
                results = history.get("outputs", {}).get("11", {}).get("images", [])
                if results:
                    return results
                if status.get("completed") or status.get("status_str") == "success":
                    raise ValueError(
                        "ComfyUI completed the graph without returning generated frames."
                    )
            time.sleep(0.6)
        raise TimeoutError(
            "This shot exceeded four hours inside ComfyUI. Check the local generation queue."
        )
    except (InterruptedError, TimeoutError, httpx.HTTPError):
        _cancel_prompt(client, job)
        raise


def _encode(result_frames, client, output, duration, width, height, cancelled, progress):
    # A 90 kHz timescale keeps cuts on the supplied audio/shot timeline even when
    # the last generated frame is needed for only part of its 1/16 s interval.
    count = max(1, math.ceil(duration * FPS - 1e-9))
    if len(result_frames) < count:
        raise ValueError(
            f"ComfyUI returned {len(result_frames)} frames; the shot requires {count}."
        )
    ticks = Fraction(1, 90000)
    with av.open(str(output), "w", options={"movflags": "+faststart"}) as target:
        stream = target.add_stream("libx264", rate=FPS)
        stream.width, stream.height = width, height
        stream.pix_fmt = "yuv420p"
        stream.time_base = stream.codec_context.time_base = ticks
        stream.options = {"preset": "veryfast", "crf": "17", "bf": "0", "tune": "zerolatency"}

        def write(packets):
            for packet in packets:
                left = duration - float(packet.pts * packet.time_base)
                packet.duration = max(1, round(min(1 / FPS, left) / packet.time_base))
                target.mux(packet)

        for i, item in enumerate(result_frames[:count]):
            _check(cancelled)
            ref = {k: item[k] for k in ("filename", "subfolder", "type")}
            reply = client.get("/view", params=ref)
            reply.raise_for_status()
            with Image.open(BytesIO(reply.content)) as image:
                if image.size != (width, height):
                    raise ValueError(
                        f"Unexpected generated dimensions {image.size}; expected {width}×{height}."
                    )
                frame = av.VideoFrame.from_image(image.convert("RGB"))
            frame.pts = round(i / FPS / ticks)
            frame.time_base = ticks
            write(stream.encode(frame))
            progress(0.85 + 0.14 * (i + 1) / count)
        write(stream.encode())


def _cmd(args):
    result = subprocess.run(
        [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(
            "FFmpeg could not prepare the video. " + result.stderr.decode(errors="replace")[-500:]
        )


def _input_shot(source, path, start, duration, frames, width, height):
    from .restyle import frames as source_frames
    from .restyle import image_of

    # Resolve VFR and trim boundaries on the original presentation clock before
    # sampling the model's 16 Hz control sequence. Pad the final partial window
    # with its final source picture so no imagery from the next shot leaks in.
    decoded = source_frames(source, start, start + duration)
    try:
        following = next(decoded, None)
        previous = None
        if following is None:
            raise ValueError("The selected range has no source video frames.")
        with av.open(str(path), "w") as guide:
            video = guide.add_stream("libx264", rate=FPS)
            video.width, video.height = width, height
            video.pix_fmt = "yuv420p"
            video.options = {"crf": "16", "preset": "veryfast"}
            for index in range(frames):
                sec = start + index / FPS
                while following is not None and following[0] <= sec + 0.00001:
                    previous = following[2]
                    following = next(decoded, None)
                picture = (
                    Image.new("RGB", (width, height))
                    if previous is None
                    else ImageOps.pad(
                        image_of(previous),
                        (width, height),
                        method=Image.Resampling.LANCZOS,
                        color="black",
                    )
                )
                for packet in video.encode(av.VideoFrame.from_image(picture)):
                    guide.mux(packet)
            for packet in video.encode():
                guide.mux(packet)
    finally:
        decoded.close()


def generate_shot(
    output: Path,
    *,
    prompt,
    model,
    duration,
    width,
    height,
    seed,
    source=None,
    start=0.0,
    reference=None,
    progress=lambda n: None,
    cancelled=lambda: False,
):
    from .cinema_runtime import acquire_local

    if (
        not prompt.strip()
        or model not in MODELS
        or not math.isfinite(duration)
        or not (0 < duration <= MAX_SHOT + 0.000001)
    ):
        raise ValueError("Choose a Wan model, a shot prompt, and a duration up to five seconds.")
    if (
        any(not isinstance(v, int) or v < 64 or v % 16 for v in (width, height))
        or width * height > 1280 * 720
    ):
        raise ValueError(
            "Wan dimensions must be multiples of 16 within the supported video profile."
        )
    if model == "wan-vace-1.3b" and width * height > 832 * 480:
        raise ValueError("Choose a 480p-size frame for Wan VACE 1.3B.")
    _check(cancelled)
    frames = 1 + 4 * math.ceil((max(1, math.ceil(duration * FPS - 1e-9)) - 1) / 4)
    frames = max(5, frames)
    with (
        tempfile.TemporaryDirectory(prefix="ac-wan-", dir=output.parent) as directory,
        acquire_local(cancelled),
    ):
        ready = probe_engine(model)
        if not ready["ready"]:
            raise ValueError(ready["error"] + " " + ", ".join(ready["missing"] + ready["nodes"]))
        work = Path(directory)
        with httpx.Client(base_url=ready["address"], timeout=60, trust_env=False) as client:
            file_ref = ref = None
            if source is not None:
                file = work / "guide.mp4"
                _input_shot(source, file, start, duration, frames, width, height)
                file_ref = _upload(client, file)
            if reference:
                ref = _upload(client, reference)
            _check(cancelled)
            progress(0.08)
            graph = workflow(ready["models"], prompt, width, height, frames, seed, file_ref, ref)
            results = _frames_from_comfy(client, graph, cancelled, progress)
            progress(0.85)
            part = work / "generated.mp4"
            _encode(results, client, part, duration, width, height, cancelled, progress)
            _check(cancelled)
            part.replace(output)
            progress(1.0)


def _dimensions(source, resolution="480p"):
    info = probe(source)
    if not info.width or not info.height:
        raise ValueError("This source has no video dimensions.")
    longest, shortest = (1280, 720) if resolution == "720p" else (832, 480)
    scale = min(
        1.0, longest / max(info.width, info.height), shortest / min(info.width, info.height)
    )
    return tuple(max(64, int(v * scale / 16) * 16) for v in (info.width, info.height))


def _timeline(source, start, end, cancelled):
    from scenedetect import SceneManager, open_video
    from scenedetect.detectors import ContentDetector

    video = open_video(str(source))
    manager = SceneManager()
    manager.add_detector(ContentDetector(min_scene_len=max(1, round(0.35 * video.frame_rate))))
    video.seek(start)

    # Use the detector's callback to offer cancellation during longer scans.
    def on_cut(frame, num):
        _check(cancelled)

    manager.detect_scenes(
        video=video,
        end_time=end,
        frame_skip=max(0, int(video.frame_rate // 12) - 1),
        callback=on_cut,
        show_progress=False,
    )
    _check(cancelled)
    cuts = [
        a.get_seconds()
        for a, _ in manager.get_scene_list()
        if start + 0.08 < a.get_seconds() < end - 0.08
    ]
    points = [start, *sorted(set(cuts)), end]
    segments = []
    for index, (a, b) in enumerate(zip(points, points[1:], strict=False)):
        count = max(1, math.ceil((b - a) / MAX_SHOT - 1e-9))
        for unit in range(count):
            segments.append((a + (b - a) * unit / count, a + (b - a) * (unit + 1) / count, index))
    return segments


def render_scene(
    source, output, *, start, end, prompt, model, seed, progress, cancelled, resolution="480p"
):
    source, output = Path(source), Path(output)
    if not (0 <= start < end):
        raise ValueError("Choose a scene range with a positive duration.")
    if resolution == "720p" and model != "wan-vace-14b":
        raise ValueError("720p is supported with Wan VACE 14B.")
    width, height = _dimensions(source, resolution)
    segments = _timeline(source, float(start), float(end), cancelled)
    progress(0.02)
    with tempfile.TemporaryDirectory(prefix="ac-redraw-", dir=output.parent) as directory:
        work = Path(directory)
        names = []
        ref = work / "continuity.png"
        previous_group = None
        for index, (a, b, group) in enumerate(segments):
            _check(cancelled)
            segment = work / f"shot-{index:06}.mp4"
            # The last generated picture guides character appearance across windows
            # of one continuous scene. Clear the reference at a real camera cut.
            generate_shot(
                segment,
                source=source,
                start=a,
                duration=b - a,
                prompt=prompt,
                model=model,
                width=width,
                height=height,
                seed=(seed + group) % (2**53 - 1),
                reference=ref if group == previous_group and ref.exists() else None,
                progress=lambda p, shot_start=a, shot_end=b: progress(
                    0.02
                    + 0.94 * ((shot_start - start) + (shot_end - shot_start) * p) / (end - start)
                ),
                cancelled=cancelled,
            )
            if index + 1 < len(segments) and segments[index + 1][2] == group:
                with av.open(str(segment)) as movie:
                    last = None
                    for frame in movie.decode(video=0):
                        last = frame
                    if last is None:
                        raise ValueError("No generated continuity frame was available.")
                    last.to_image().save(ref)
            previous_group = group
            names.append(f"file '{segment.name}'\nduration {b - a:.9f}")
        manifest = work / "edit.ffconcat"
        manifest.write_text("\n".join(names) + "\n", encoding="ascii")
        with av.open(str(source)) as original:
            compatible = all(
                s.codec_context.name in {"aac", "mp3", "alac", "ac3", "eac3"}
                for s in original.streams.audio
            )
        whole = start == 0 and end >= probe(source).duration_s - 0.00001
        _check(cancelled)
        cmd = ["-f", "concat", "-safe", "1", "-i", manifest]
        if start:
            cmd += ["-ss", start]
        cmd += [
            "-i",
            source,
            "-map",
            "0:v:0",
            "-map",
            "1:a?",
            "-c:v",
            "copy",
            "-c:a",
            "copy" if whole and compatible else "aac",
            "-t",
            end - start,
            "-map_metadata",
            "-1",
            "-movflags",
            "+faststart",
            work / "scene.mp4",
        ]
        _cmd(cmd)
        _check(cancelled)
        (work / "scene.mp4").replace(output)
        progress(1)
