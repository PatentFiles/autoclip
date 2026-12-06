"""Server-owned capabilities, quotes and credential envelopes."""

import base64
import math
import os
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, model_validator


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
}
SECRET_ENV = {
    "higgsfield": "HIGGSFIELD_KEY",
    "runpod": "RUNPOD_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
PRODUCTS = ("regular", "pro", "topup")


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
    aspect: Literal["16:9", "9:16", "1:1"] = "16:9"
    production_preset_id: UUID | None = None
    max_credits: int | None = Field(default=None, ge=0)
    source_path: str | None = Field(default=None, max_length=300)

    youtube_video_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9_-]{11}$")
    sponsor_ranges: list[SponsorRange] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def verify(self):
        c = CAPS.get(self.capability)
        if c is None:
            raise ValueError("Unknown capability")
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
    return max(0, int(os.getenv("CREDITS_RUNPOD_PRODUCTION") or 0))


def quote(order, production=None):
    """An operator must set every sell rate from benchmarked cost before company billing works."""
    if order.funding == "byok":
        return 0
    name = "CREDITS_" + order.capability.upper().replace("-", "_")
    rate = Decimal(os.getenv(name, "0"))
    if not rate.is_finite() or rate <= 0:
        raise ValueError("Company pricing has not been configured")
    units = order.seconds if CAPS[order.capability].maximum > 1 else 1
    if order.capability in ("runpod-clip", "runpod-podcast"):
        units = math.ceil(units / 60)
    return math.ceil(units * rate) + production_surcharge(order, production)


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
    """Never enable a company-funded model at a loss when cost guarding is on.

    Measured provider cost and credit-net-revenue must use the SAME charge unit:
    per output second, per started source minute, or per result.
    """
    try:
        suffix = cap.upper().replace("-", "_")
        rate = Decimal(os.getenv("CREDITS_" + suffix, "0"))
        if not rate.is_finite() or rate <= 0:
            return False
        if os.getenv("ENFORCE_UNIT_ECONOMICS", "0") != "1":
            return True
        cost = Decimal(os.environ["COST_USD_" + suffix])
        revenue = Decimal(os.environ["NET_USD_PER_CREDIT"])
        margin = Decimal(os.getenv("TARGET_GROSS_MARGIN", "0.60"))
        return (cost.is_finite() and cost > 0 and revenue.is_finite() and revenue > 0
                and margin.is_finite() and 0 <= margin < 1
                and rate * revenue * (1 - margin) >= cost)
    except (ArithmeticError, KeyError, ValueError):
        return False
