"""Production uptime probe: real HTTPS URL logic, synthetic transport only."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

PROBE_FILE = Path(__file__).resolve().parents[2] / "packaging" / "qa" / "phase6_uptime.py"
_spec = importlib.util.spec_from_file_location("autoclip_uptime", PROBE_FILE)
uptime = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(uptime)


class Response:
    status = 200

    def __init__(self, url: str, body: dict | None = None):
        self.url = url
        self.body = json.dumps(body or {}).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def geturl(self):
        return self.url

    def read(self, count: int):
        return self.body[:count]


def test_readiness_probe_enforces_https_expected_payload(monkeypatch):
    paths = []

    def get(request, timeout):
        paths.append(request.full_url)
        if request.full_url.endswith("/ready"):
            return Response(request.full_url, {"service": "autoclip-cloud", "status": "ready"})
        if request.full_url.endswith("/health"):
            return Response(request.full_url, {"service": "autoclip-cloud", "status": "ok"})
        return Response(request.full_url)

    monkeypatch.setattr(uptime, "urlopen", get)
    site = uptime.probe("https://autoclip.bolt.host", "/")
    health = uptime.probe("https://api.autoclip.example", "/health", check_json=True)
    ready = uptime.probe("https://api.autoclip.example", "/ready", check_json=True)
    assert all(item["ok"] for item in (site, health, ready))
    assert len(paths) == 3


def test_probe_rejects_wrong_service_and_untrusted_redirect(monkeypatch):
    monkeypatch.setattr(
        uptime,
        "urlopen",
        lambda request, timeout: Response(request.full_url, {"status": "ok", "service": "other"}),
    )
    assert not uptime.probe("https://api.autoclip.example", "/ready", check_json=True)["ok"]
    monkeypatch.setattr(
        uptime,
        "urlopen",
        lambda request, timeout: Response("https://attacker.invalid/ready", {"status": "ready"}),
    )
    assert not uptime.probe("https://api.autoclip.example", "/ready", check_json=True)["ok"]


def test_unsafe_non_https_uptime_endpoint_rejected():
    with pytest.raises(ValueError):
        uptime.probe("http://127.0.0.1:5000", "/ready")
    with pytest.raises(ValueError):
        uptime.probe("https://api.example/path?token=secret", "/ready")
