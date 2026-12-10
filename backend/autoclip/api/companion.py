"""Same-origin, loopback-only connection to the user's hosted account."""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ..companion import companion

router = APIRouter(prefix="/api/companion", tags=["connected desktop"])


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_token: SecretStr = Field(min_length=16, max_length=8192)
    hardware: Literal["auto", "cpu", "gpu"] = "auto"


@router.get("/status")
def status():
    return companion.status()


@router.post("/connect")
def connect(data: Connect):
    try:
        return companion.connect(
            data.access_token.get_secret_value(),
            data.hardware,
        )
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    except Exception:
        # Provider exceptions can embed bearer tokens and private URLs.
        raise HTTPException(
            503, "Could not link this computer. Check the workspace connection and sign in again."
        ) from None


@router.post("/disconnect")
def disconnect():
    return companion.disconnect()
