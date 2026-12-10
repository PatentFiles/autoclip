"""Verified hardware encoding shared by local and hosted editing workers.

An encoder being compiled into FFmpeg does not mean the user's driver can run
it. Probe an actual frame before selecting it. CPU mode is always available;
automatic mode chooses only an encoder that succeeded on this machine.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from functools import lru_cache

HARDWARE_ENV = "AUTOCLIP_COMPUTE_HARDWARE"


def mode() -> str:
    value = os.getenv(HARDWARE_ENV, "cpu")
    return value if value in {"auto", "cpu", "gpu"} else "cpu"


def _options(encoder: str, crf: int) -> list[str]:
    if encoder.endswith("_nvenc"):
        return ["-c:v", encoder, "-preset", "p5", "-rc", "vbr", "-cq", str(crf), "-b:v", "0"]
    if encoder.endswith("_videotoolbox"):
        # The VideoToolbox quality scale is different from x264 CRF.
        return ["-c:v", encoder, "-q:v", "65", "-allow_sw", "0"]
    if encoder.endswith("_qsv"):
        return ["-c:v", encoder, "-preset", "medium", "-global_quality", str(crf)]
    if encoder.endswith("_amf"):
        return [
            "-c:v",
            encoder,
            "-quality",
            "balanced",
            "-rc",
            "cqp",
            "-qp_i",
            str(crf),
            "-qp_p",
            str(crf),
        ]
    raise ValueError("Unsupported hardware encoder.")


@lru_cache(maxsize=8)
def verified_encoder(codec: str = "h264") -> str | None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or codec not in {"h264", "hevc"}:
        return None
    try:
        listing = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
        candidates = (
            [f"{codec}_videotoolbox"]
            if platform.system() == "Darwin"
            else [f"{codec}_nvenc", f"{codec}_qsv", f"{codec}_amf"]
        )
        for encoder in candidates:
            if encoder not in listing:
                continue
            trial = subprocess.run(
                [
                    ffmpeg,
                    "-nostdin",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=c=black:s=256x256:r=24",
                    "-frames:v",
                    "1",
                    "-pix_fmt",
                    "yuv420p",
                    *_options(encoder, 20),
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                timeout=15,
                check=False,
            )
            if trial.returncode == 0:
                return encoder
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def video_encoder(
    codec: str = "h264",
    *,
    crf: int = 19,
    preset: str = "medium",
    hardware: str | None = None,
) -> list[str]:
    selected = hardware or mode()
    if codec == "vp9":
        return ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(crf), "-row-mt", "1"]
    if codec not in {"h264", "hevc"}:
        raise ValueError("Unsupported video codec.")
    encoder = verified_encoder(codec) if selected in {"auto", "gpu"} else None
    # HEVC may lack a hardware implementation even when H.264 is accelerated.
    # Use CPU for that codec; the UI describes acceleration as availability-based.
    args = (
        _options(encoder, crf)
        if encoder
        else [
            "-c:v",
            "libx265" if codec == "hevc" else "libx264",
            "-crf",
            str(crf),
            "-preset",
            preset,
        ]
    )
    return args + (["-tag:v", "hvc1"] if codec == "hevc" else [])


def hardware_report() -> dict:
    encoder = verified_encoder()
    return {
        "cpu_available": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
        "gpu_available": encoder is not None,
        "gpu_name": {
            "h264_nvenc": "NVIDIA NVENC",
            "h264_videotoolbox": "Apple VideoToolbox",
            "h264_qsv": "Intel Quick Sync",
            "h264_amf": "AMD AMF",
        }.get(encoder, ""),
        "encoders": ["libx264", *([encoder] if encoder else [])],
    }
