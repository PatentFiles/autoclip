"""Server-owned capabilities, quotes and credential envelopes."""

import base64
import math
import os
import secrets
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import pricing


@dataclass(frozen=True)
class Capability:
    provider: str
    input: str
    maximum: int
    model_env: str | None = None
    minimum: int = 1

    def configured(self):
        return self.model_env is None or bool(os.getenv(self.model_env))


CAPS = {
    "higgsfield-video": Capability("higgsfield", "prompt", 20, minimum=3),
    "higgsfield-edit": Capability("higgsfield", "file", 20, minimum=3),
    "openai-thumbnail-edit": Capability("openai", "file", 1, "OPENAI_IMAGE_MODEL"),
    "openai-thumbnail": Capability("openai", "prompt", 1, "OPENAI_IMAGE_MODEL"),
    "openai-copy": Capability("openai", "prompt", 1, "OPENAI_TEXT_MODEL"),
    "anthropic-copy": Capability("anthropic", "prompt", 1, "ANTHROPIC_TEXT_MODEL"),
    "gemini-copy": Capability("gemini", "prompt", 1, "GEMINI_TEXT_MODEL"),
    "runpod-video": Capability("runpod", "prompt", 20, "RUNPOD_GENERATION_ENDPOINT_ID", minimum=3),
    "runpod-scene": Capability("runpod", "file", 20, "RUNPOD_GENERATION_ENDPOINT_ID", minimum=3),
    "runpod-clip": Capability("runpod", "file", 7200, "RUNPOD_CLIP_ENDPOINT"),
    "runpod-podcast": Capability("runpod", "file", 7200, "RUNPOD_PODCAST_ENDPOINT"),
    "runpod-music": Capability("runpod", "file", 360, "RUNPOD_MUSIC_ENDPOINT"),
}
SECRET_ENV = {
    "higgsfield": "HIGGSFIELD_KEY",
    "runpod": "RUNPOD_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
PRODUCTS = tuple(p["id"] for p in pricing.plans() + pricing.packs() if p["id"] != "free") + (
    "topup",
)  # Legacy top-up for old webhook receipts


def live_tier(account, now):
    return account["tier"] if account["paid_until"] and account["paid_until"] > now else "free"


class SponsorRange(BaseModel):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    label: str = Field(default="", max_length=120)


class Order(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    capability: str
    funding: Literal["company", "byok"]
    prompt: str = Field(default="", max_length=6000)
    seconds: int = Field(default=5, ge=1, le=7200)
    aspect: Literal["16:9", "9:16", "1:1", "4:5", "21:9"] = "16:9"
    production_preset_id: UUID | None = None
    max_clips: int = Field(default=1, ge=1, le=20)
    clip_mode: Literal["dialogue", "music"] = "dialogue"
    max_credits: int | None = Field(default=None, ge=0)
    source_path: str | None = Field(default=None, max_length=300)

    youtube_video_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{11}$")
    sponsor_ranges: list[SponsorRange] = Field(default_factory=list, max_length=100)
    # Studio-only: these values are frozen by the owned project + edit revision.
    music_resolution: Literal["1080p", "1440p", "4k", "6k", "8k"] = "1080p"
    music_codec: Literal["h264", "hevc", "vp9"] = "h264"
    music_format: Literal["mp4", "webm"] = "mp4"
    music_caption: bool = False
    music_grade: bool = False
    music_style: str = ""
    compute_target: Literal["cloud", "local"] = "cloud"
    device_id: UUID | None = None
    hardware: Literal["auto", "cpu", "gpu"] = "auto"
    music_timeline_hash: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def verify(self):
        editing = self.capability in {"runpod-clip", "runpod-podcast", "runpod-music"}
        if self.compute_target == "local" and (
            not editing or not self.device_id or self.funding != "company"
        ):
            raise ValueError("Choose an owned desktop for a local editing job.")
        if self.compute_target == "cloud" and self.device_id is not None:
            raise ValueError("A desktop can only be assigned to local processing.")
        if self.capability != "runpod-clip" and self.max_clips != 1:
            raise ValueError("Multiple highlights are supported only for clipping")
        c = CAPS.get(self.capability)
        if c is None:
            raise ValueError("Unknown capability")
        if self.capability == "runpod-music":
            from . import music_video

            if (
                not self.music_timeline_hash
                or self.music_style not in music_video.STYLES
                or self.music_resolution not in music_video.OUTPUTS
                or self.music_codec not in music_video.OUTPUTS[self.music_resolution]["codecs"]
                or (self.music_format == "webm") != (self.music_codec == "vp9")
            ):
                raise ValueError("Use an approved, edited music video render manifest.")
        elif self.music_timeline_hash or self.music_style or self.music_caption or self.music_grade:
            raise ValueError("Music render settings require a music video project.")
        if self.aspect not in ("16:9", "9:16", "1:1") and self.capability != "runpod-music":
            raise ValueError("This video model supports only standard aspect ratios.")
        if self.production_preset_id and self.capability not in ("runpod-clip", "runpod-podcast"):
            raise ValueError("Production presets are available for clips and podcasts")
        if self.youtube_video_id and (self.capability != "runpod-clip" or self.source_path):
            raise ValueError(
                "A YouTube source is available only for clipping and cannot be combined with a file"
            )
        if self.sponsor_ranges and (
            self.capability not in ("runpod-clip", "runpod-podcast")
            or any(r.end <= r.start or r.end > self.seconds for r in self.sponsor_ranges)
        ):
            raise ValueError(
                "Sponsor ranges must fit within the declared source duration of a clip or podcast"
            )
        if c.input == "file":
            if (
                self.capability in ("higgsfield-edit", "openai-thumbnail-edit", "runpod-scene")
                and not self.prompt.strip()
            ):
                raise ValueError("Describe the desired appearance")
            if not self.source_path and not self.youtube_video_id:
                raise ValueError("Select an uploaded source")
        elif self.source_path or not self.prompt.strip():
            raise ValueError("A prompt is required for this model")
        if c.maximum > 1 and not c.minimum <= self.seconds <= c.maximum:
            raise ValueError("Duration is outside the model limits")
        return self


def production_surcharge(order, production=None):
    if (
        order.funding == "byok"
        or not production
        or not any(k in production for k in ("intro", "outro", "music"))
    ):
        return 0
    base = max(
        0, int(os.getenv("CREDITS_RUNPOD_PRODUCTION") or pricing.catalog()["production_surcharge"])
    )
    return base * (order.max_clips if order.capability == "runpod-clip" else 1)


def quote(order, production=None):
    """An operator must set every sell rate from benchmarked cost before company billing works."""
    if order.funding == "byok" or order.compute_target == "local":
        return 0
    rate = pricing.rate(order.capability)
    if order.capability == "runpod-music":
        from . import music_video

        return music_video.render_estimate(
            order.seconds,
            order.music_resolution,
            captions=order.music_caption,
            auto_grade=order.music_grade,
            style=order.music_style,
            base_credits_per_minute=float(rate),
        )["total"]
    if not rate.is_finite() or rate <= 0:
        raise ValueError("Company pricing has not been configured")
    units = order.seconds if CAPS[order.capability].maximum > 1 else 1
    if order.capability in ("runpod-clip", "runpod-podcast"):
        units = math.ceil(units / 60)
    return (
        math.ceil(units * rate)
        + production_surcharge(order, production)
        + (order.max_clips - 1 if order.capability == "runpod-clip" else 0)
    )


def envelope(uid, provider, raw=None, blob=None):
    key = base64.urlsafe_b64decode(os.environ["CREDENTIAL_KEK"])
    if len(key) != 32:
        raise ValueError("A 32-byte credential encryption key is required")
    cipher = AESGCM(key)
    aad = f"autoclip:v1:{uid}:{provider}".encode()
    if raw is not None:
        nonce = secrets.token_bytes(12)
        return nonce + cipher.encrypt(nonce, raw.encode(), aad)
    blob = bytes(blob)
    return cipher.decrypt(blob[:12], blob[12:], aad).decode()


def rate_configured(cap):
    """Check the measured cost against the lowest net retail credit yield."""
    return pricing.cost_guard(cap)
