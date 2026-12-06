"""Regression tests for website security gates, API routes and cloud unit economics."""

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cloud import integrations, monitoring, publishing
from cloud.app import app
from cloud.core import rate_configured

protected = [
    ("GET", "/v1/integrations/status"),
    ("POST", "/v1/integrations/drive/authorize"),
    ("GET", "/v1/integrations/drive/files"),
    ("DELETE", "/v1/integrations/drive"),
    ("POST", "/v1/channels/00000000-0000-4000-8000-000000000000/scan"),
    ("POST", "/v1/referrals/invite"),
    ("POST", "/v1/publishing/youtube/schedule"),
]


@pytest.mark.parametrize("method,path", protected)
def test_website_endpoints_need_a_valid_session(method, path):
    client = TestClient(app)
    answer = client.request(method, path, json={})
    assert answer.status_code in (401, 403), (path, answer.text)


def test_oauth_is_disabled_without_hosted_credentials(monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID", raising=False)
    assert integrations.status()["providers"]["drive"]["configured"] is False
    assert integrations.status()["providers"]["youtube"]["configured"] is False
    with pytest.raises(HTTPException) as exc:
        integrations.start_authorization("00000000-0000-4000-8000-000000000000", "youtube")
    assert exc.value.status_code == 503


def test_unknown_provider_is_never_authorized():
    with pytest.raises(HTTPException) as exc:
        integrations.client("instagram")
    assert exc.value.status_code == 404


def test_monitor_rejects_non_channel_urls_before_network():
    with pytest.raises(HTTPException) as exc:
        monitoring.lookup(None, "https://unsafe.example/video")
    assert exc.value.status_code == 422


def test_publication_defaults_to_private():
    request = publishing.PublishRequest(export_id="00000000-0000-4000-8000-000000000000")
    assert request.privacy == "private"
    with pytest.raises(ValidationError):
        publishing.PublishRequest(export_id=request.export_id, privacy="public")


def test_company_credits_require_measured_margin_when_enabled(monkeypatch):
    monkeypatch.setenv("ENFORCE_UNIT_ECONOMICS", "1")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "10")
    monkeypatch.setenv("NET_USD_PER_CREDIT", ".05")
    monkeypatch.setenv("TARGET_GROSS_MARGIN", ".60")
    monkeypatch.delenv("COST_USD_RUNPOD_CLIP", raising=False)
    assert not rate_configured("runpod-clip")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", ".30")
    assert not rate_configured("runpod-clip")
    monkeypatch.setenv("COST_USD_RUNPOD_CLIP", ".10")
    assert rate_configured("runpod-clip")
