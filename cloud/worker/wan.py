"""Bounded Wan generation on a private per-job ComfyUI instance."""

from __future__ import annotations

import argparse
import json
import math
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from autoclip.pipeline import cinema_models, cinema_motion, music_diffusion, music_edit
from autoclip.pipeline.ffmpeg import ffmpeg_path, ffprobe_path, probe

TEXT_MODELS = ("wan21_t2v_1_3b", "wan22_ti2v_5b")
SCENE_MODELS = ("wan-vace-1.3b", "wan-vace-14b")
ASPECTS = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (960, 960)}
MAX_SECONDS = 20


def model_id(scene):
    choices = SCENE_MODELS if scene else TEXT_MODELS
    setting = "WAN_SCENE_MODEL" if scene else "WAN_TEXT_MODEL"
    model = os.getenv(setting, choices[0])
    if model not in choices:
        raise ValueError(f"Unknown worker model in {setting}.")
    return model


def model_root():
    return Path(os.getenv("WAN_MODELS_DIR", "/runpod-volume/autoclip/models")).resolve()


def seal(root, model):
    return root / (".verified-" + model + ".json")


def stamp(root, model):
    values = {}
    for a in cinema_models.MODELS[model]:
        file = root / a.folder / a.filename
        if not file.is_file() or file.stat().st_size != a.bytes:
            raise ValueError(
                f"Missing or incomplete {a.filename}. Prepare the worker model volume."
            )
        values[a.filename] = [a.sha, a.bytes, file.stat().st_mtime_ns]
    return values


def prepare(root, model):
    """Operator-only download. install_one verifies SHA256 even for populated volumes."""
    root.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(90, connect=12)) as client:
        for a in cinema_models.MODELS[model]:
            cinema_models.install_one(a, root, stop=stop, progress=lambda n: None, client=client)
    marker = seal(root, model)
    tmp = marker.with_suffix("." + secrets.token_hex(5) + ".tmp")
    try:
        tmp.write_text(json.dumps(stamp(root, model), sort_keys=True), encoding="utf8")
        os.replace(tmp, marker)
    finally:
        tmp.unlink(missing_ok=True)


def ready_volume(root, model):
    try:
        verified = json.loads(seal(root, model).read_text(encoding="utf8"))
    except (FileNotFoundError, json.JSONDecodeError) as e:
        raise ValueError(
            "Run prepare-models on the persistent worker volume before taking orders."
        ) from e
    if verified != stamp(root, model):
        raise ValueError(
            "Model volume has changed. Verify it with prepare-models before rendering."
        )


def validate(prompt, seconds, aspect):
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 6000:
        raise ValueError("Enter a shot description between 1 and 6000 characters.")
    if type(seconds) is not int or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError("Choose a generation length between 1 and 20 seconds.")
    if aspect not in ASPECTS:
        raise ValueError("Choose 16:9, 9:16 or 1:1.")


@contextmanager
def transient_comfy_directory(folder):
    """Remove a terminated sidecar's files after Windows releases log handles.

    A process can exit before Windows releases its inherited file handle.
    Retry a bounded number of times rather than leaking render workspaces or
    obscuring a successful render with a transient WinError 32.
    """
    directory = Path(tempfile.mkdtemp(prefix="wan-comfy-", dir=folder))
    try:
        yield directory
    finally:
        for attempt in range(30):
            try:
                shutil.rmtree(directory)
                break
            except PermissionError:
                if attempt == 29:
                    raise
                time.sleep(0.1)


@contextmanager
def comfy(folder, model):
    """One isolated input/output directory and GPU process per customer render.

    The server stays warm across the shots of a render. It shares the handler
    child's process group, so the outer billing timeout also kills GPU work.
    """
    root = model_root()
    ready_volume(root, model)
    entry = Path(os.getenv("WAN_COMFY_HOME", "/opt/ComfyUI")) / "main.py"
    if not entry.is_file():
        raise ValueError("Use the AutoClip GPU worker image for Wan generation.")
    with transient_comfy_directory(folder) as work:
        # A JSON object is also a YAML mapping accepted by Comfy's extra path loader.
        paths = work / "volume.yaml"
        paths.write_text(
            json.dumps(
                {
                    "autoclip": {
                        "base_path": str(root),
                        **{a.folder: a.folder for a in cinema_models.MODELS[model]},
                    }
                }
            ),
            encoding="utf8",
        )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        command = [
            sys.executable,
            str(entry),
            "--listen",
            "127.0.0.1",
            "--port",
            str(port),
            "--base-directory",
            str(work),
            "--user-directory",
            str(work / "user"),
            "--extra-model-paths-config",
            str(paths),
            "--disable-auto-launch",
            "--disable-all-custom-nodes",
            "--disable-api-nodes",
        ]
        (work / "user").mkdir()
        sidecar_env = {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PATH",
                "HOME",
                "TMPDIR",
                "LD_LIBRARY_PATH",
                "NVIDIA_VISIBLE_DEVICES",
                "NVIDIA_DRIVER_CAPABILITIES",
                "CUDA_VISIBLE_DEVICES",
                "CUDA_DEVICE_ORDER",
                "CUDA_MODULE_LOADING",
                "PYTORCH_CUDA_ALLOC_CONF",
                "OMP_NUM_THREADS",
                "LANG",
                "SYSTEMROOT",
                "SystemRoot",
                "WINDIR",
                "TEMP",
                "TMP",
                "VIRTUAL_ENV",
            }
        }
        with (work / "comfy.log").open("wb") as log:
            server = subprocess.Popen(
                command, cwd=entry.parent, env=sidecar_env, stdout=log, stderr=log
            )
            old_motion, old_text = cinema_motion.ADDRESSES, music_diffusion.ADDRESSES
            try:
                with httpx.Client(base_url=url, trust_env=False, timeout=2) as client:
                    until = time.monotonic() + 120
                    while time.monotonic() < until:
                        if server.poll() is not None:
                            raise ValueError(
                                "ComfyUI failed to start on the GPU worker. Check "
                                "the worker image and driver."
                            )
                        try:
                            response = client.get("/system_stats")
                        except httpx.RequestError:
                            time.sleep(0.4)
                            continue
                        if response.is_success:
                            devices = response.json().get("devices", [])
                            if not any(
                                str(g.get("type", "")).lower() == "cuda"
                                and g.get("vram_total", 0) > 0
                                for g in devices
                            ):
                                raise ValueError("A CUDA GPU is unavailable on this worker.")
                            break
                        time.sleep(0.4)
                    else:
                        raise ValueError(
                            "ComfyUI did not become ready before the worker startup timeout."
                        )
                cinema_motion.ADDRESSES = music_diffusion.ADDRESSES = (url,)
                yield
            finally:
                cinema_motion.ADDRESSES, music_diffusion.ADDRESSES = old_motion, old_text
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()


def ff(args):
    subprocess.run(
        [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
        check=True,
        capture_output=True,
    )


def frame_count(path):
    # The container duration may come from a longer audio stream. Count actual
    # encoded video packets on these bounded 24 fps files before billing succeeds.
    raw = subprocess.check_output(
        [
            ffprobe_path(),
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(path),
        ],
        timeout=60,
    )
    try:
        return int(raw.strip())
    except ValueError as e:
        raise ValueError("The worker returned an unreadable video track.") from e


def letterbox(w, h):
    return (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    )


def generate_text(folder: Path, output: Path, prompt: str, seconds: int, aspect: str):
    validate(prompt, seconds, aspect)
    model = model_id(False)
    w, h = music_edit.dimensions(model, aspect)
    with tempfile.TemporaryDirectory(prefix="wan-shot-", dir=folder) as tmp, comfy(folder, model):
        work = Path(tmp)
        n = math.ceil(seconds / 5)
        # Short latent windows bound peak VRAM, while 24 fps frame allocation
        # makes the assembled delivery match the length that was quoted.
        bounds = [round(i * seconds * 24 / n) for i in range(n + 1)]
        names = []
        for i, (a, b) in enumerate(zip(bounds, bounds[1:], strict=False)):
            name = f"shot-{i:03d}.mp4"
            music_diffusion.generate_shot(
                work / name,
                prompt=prompt,
                model=model,
                duration=(b - a) / 24,
                width=w,
                height=h,
                seed=secrets.randbits(31),
                progress=lambda _: None,
                cancelled=lambda: False,
            )
            names.append(f"file '{name}'\nduration {(b - a) / 24:.9f}\n")
        listing = work / "clips.ffconcat"
        listing.write_text("ffconcat version 1.0\n" + "".join(names), encoding="ascii")
        target = work / "video.mp4"
        ff(
            [
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                listing,
                "-map",
                "0:v:0",
                "-an",
                "-vf",
                letterbox(*ASPECTS[aspect]) + ",fps=24",
                "-frames:v",
                seconds * 24,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-movflags",
                "+faststart",
                target,
            ]
        )
        if abs(frame_count(target) - seconds * 24) > 1:
            raise ValueError("The generation service returned a truncated shot.")
        os.replace(target, output)
    return output


def generate_scene(
    folder: Path, output: Path, prompt: str, seconds: int, aspect: str, source: Path
):
    validate(prompt, seconds, aspect)
    model = model_id(True)
    info = probe(source)
    if not info.has_video or info.duration_s < seconds - 0.045:
        raise ValueError("Choose a video containing the full number of seconds in this quote.")
    with tempfile.TemporaryDirectory(prefix="wan-scene-", dir=folder) as tmp, comfy(folder, model):
        work = Path(tmp)
        guide = work / "guide.mkv"
        # Only the quoted prefix goes into scene detection, conditioning and sampling.
        w, h = music_edit.dimensions("wan21_t2v_1_3b", aspect)
        ff(
            [
                "-i",
                source,
                "-t",
                seconds,
                "-map",
                "0:V:0",
                "-map",
                "0:a:0?",
                "-map_metadata",
                "-1",
                "-vf",
                letterbox(w, h) + ",fps=24",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "16",
                "-c:a",
                "pcm_s24le",
                guide,
            ]
        )
        if abs(frame_count(guide) - seconds * 24) > 1:
            raise ValueError("The source picture is shorter than the quoted duration.")
        rendered = work / "recreated.mp4"
        cinema_motion.render_scene(
            guide,
            rendered,
            start=0,
            end=seconds,
            prompt=prompt,
            model=model,
            seed=secrets.randbits(31),
            progress=lambda _: None,
            cancelled=lambda: False,
        )
        # Remux the original source soundtrack, not a generated track.
        target = work / "finished.mp4"
        ff(
            [
                "-i",
                rendered,
                "-i",
                source,
                "-t",
                seconds,
                "-map",
                "0:v:0",
                "-map",
                "1:a:0?",
                "-map_metadata",
                "-1",
                "-vf",
                letterbox(*ASPECTS[aspect]) + ",fps=24",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "18",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                target,
            ]
        )
        video = probe(target)
        if abs(frame_count(target) - seconds * 24) > 1 or info.has_audio != video.has_audio:
            raise ValueError("The generated scene has incomplete picture or sound.")
        os.replace(target, output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare-models", "check-models"])
    opts = parser.parse_args()
    for model in (model_id(False), model_id(True)):
        (prepare if opts.action == "prepare-models" else ready_volume)(model_root(), model)
        print("Verified", model, flush=True)
