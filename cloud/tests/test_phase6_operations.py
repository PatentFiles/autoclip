"""Phase 6 production startup, readiness, deployment configuration and safe logs.

No external API credentials, paid jobs, production DB access or live network
calls. TestClient activates real ASGI lifespan in the preflight tests.
"""

from __future__ import annotations

import base64
import json
import logging
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from cloud import operations
from cloud.app import app


def valid_production_config() -> dict[str, str]:
    return {
        "AUTOCLIP_ENV": "production",
        "SUPABASE_URL": "https://qa-project.supabase.co",
        "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_qa-only",
        "SUPABASE_SERVER_KEY": "sb_secret_not-real-qa-only",
        "DATABASE_URL": ("postgresql://app:synthetic@db.qa.example/postgres?sslmode=require"),
        "WEB_ORIGIN": "https://autoclip.bolt.host",
        "CLOUD_API_PUBLIC_URL": "https://api.autoclip.example",
        "CREDENTIAL_KEK": base64.urlsafe_b64encode(b"x" * 32).decode(),
        "ENFORCE_UNIT_ECONOMICS": "1",
        "TARGET_GROSS_MARGIN": "0.6",
    }


def test_production_config_requires_private_keys_and_tls_not_loggable_values():
    conf = valid_production_config()
    assert operations.deployment_problems(conf) == []
    conf["SUPABASE_SERVER_KEY"] = ""
    conf["DATABASE_URL"] = "postgresql://private:SUPER_SECRET_SENTINEL@db.qa.example/postgres"
    conf["WEB_ORIGIN"] = "http://autoclip.bolt.host"
    conf["ENFORCE_UNIT_ECONOMICS"] = "0"
    errors = operations.deployment_problems(conf)
    assert any("SUPABASE_SERVER_KEY" in e for e in errors)
    assert any("DATABASE_URL" in e for e in errors)
    assert any("WEB_ORIGIN" in e for e in errors)
    assert any("ENFORCE_UNIT_ECONOMICS" in e for e in errors)
    with pytest.raises(RuntimeError) as exc:
        operations.require_deployment_configuration(conf)
    assert "SUPER_SECRET_SENTINEL" not in str(exc.value)


def test_staging_requires_separate_frontend_origin_and_prod_key():
    config = valid_production_config()
    config["AUTOCLIP_ENV"] = "staging"
    assert any("distinct origin" in e for e in operations.deployment_problems(config))
    config["WEB_ORIGIN"] = "https://staging.autoclip.example"
    assert operations.deployment_problems(config) == []
    config["CREDENTIAL_KEK"] = "not-a-real-key"
    assert any("CREDENTIAL_KEK" in e for e in operations.deployment_problems(config))


def test_production_app_refuses_to_start_without_secrets(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_ENV", "production")
    monkeypatch.delenv("CLOUD_API_PUBLIC_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="deployment preflight failed"), TestClient(app):
        pytest.fail("ASGI app should not have started without environment validation")


def test_liveness_and_readiness_are_independent_without_database(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_ENV", "test")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with TestClient(app) as client:
        heartbeat = client.get("/health")
        readiness = client.get("/ready")
    assert heartbeat.status_code == 200
    assert heartbeat.json()["status"] == "ok"
    assert readiness.status_code == 503
    assert readiness.json() == {"detail": "Database dependency is unavailable."}


def test_actual_disposable_database_passes_readiness(tenants, monkeypatch):
    monkeypatch.setenv("AUTOCLIP_ENV", "test")
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready", "service": "autoclip-cloud"}


def test_production_readiness_rejects_missing_config_before_db(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_ENV", "production")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SERVER_KEY", raising=False)
    # Explicitly bypass startup for this exercise by calling the readiness
    # function itself. Startup is verified separately as fail-closed.
    with pytest.raises(Exception) as exc:
        operations.check_readiness()
    assert getattr(exc.value, "status_code", 0) == 503


def test_safe_json_formatter_redacts_oauth_codes_and_provider_secrets():
    formatter = operations.SafeJSONFormatter()
    record = logging.LogRecord(
        "autoclip.http",
        logging.INFO,
        "",
        1,
        "callback?code=OPAQUE_SECRET_SENTINEL&token=TOKEN_SENTINEL&state=STATE_SENTINEL",
        (),
        None,
    )
    record.request_id = uuid4().hex
    record.route = "/v1/integrations/oauth/callback"
    record.http_method = "GET"
    record.status_code = 303
    result = json.loads(formatter.format(record))
    assert result["status_code"] == 303
    assert result["route"] == "/v1/integrations/oauth/callback"
    assert result["level"] == "INFO"
    assert "OPAQUE_SECRET_SENTINEL" not in json.dumps(result)
    assert "TOKEN_SENTINEL" not in json.dumps(result)
    assert "STATE_SENTINEL" not in json.dumps(result)


def test_api_generates_its_own_request_id_and_does_not_log_query(caplog):
    with caplog.at_level(logging.INFO, logger="autoclip.http"), TestClient(app) as client:
        response = client.get(
            "/not-a-route?token=NEVER_LOG_THIS_TOKEN",
            headers={"X-Request-ID": "attacker-provided-id"},
        )
    assert response.status_code == 404
    server_id = response.headers["x-request-id"]
    assert len(server_id) == 32
    assert server_id != "attacker-provided-id"
    assert "NEVER_LOG_THIS_TOKEN" not in caplog.text
    rows = [
        x for x in caplog.records if x.name == "autoclip.http" and x.getMessage() == "http_request"
    ]
    assert rows
    assert rows[-1].request_id == server_id
    assert rows[-1].route == "/unmatched"
    assert rows[-1].status_code == 404


def test_readiness_never_returns_secret_or_db_exception(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_ENV", "test")

    def offline():
        raise RuntimeError("internal-db-password-PRIVATE_SENTINEL")

    monkeypatch.setattr(operations, "db_ready", offline)
    with TestClient(app) as client:
        response = client.get("/ready")
    assert response.status_code == 503
    assert "PRIVATE_SENTINEL" not in response.text


def test_auth_read_retries_one_transient_network_failure(monkeypatch):
    import httpx

    from cloud import gateway

    monkeypatch.setenv("SUPABASE_URL", "https://synthetic-auth.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "synthetic-test-key")
    monkeypatch.setattr(gateway.time, "sleep", lambda _seconds: None)
    owner = str(uuid4())
    seen = []

    def sometimes_offline(url, **_kwargs):
        seen.append(url)
        if len(seen) == 1:
            raise httpx.ConnectTimeout("transient fixture disconnect")
        return httpx.Response(200, json={"id": owner}, request=httpx.Request("GET", url))

    monkeypatch.setattr(gateway.httpx, "get", sometimes_offline)
    assert gateway.identity("nonproduction-token") == owner
    assert len(seen) == 2


def test_auth_denied_session_never_retried(monkeypatch):
    import httpx

    from cloud import gateway

    monkeypatch.setenv("SUPABASE_URL", "https://synthetic-auth.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "synthetic-test-key")
    times = []

    def denied(url, **_kwargs):
        times.append(url)
        return httpx.Response(401, request=httpx.Request("GET", url))

    monkeypatch.setattr(gateway.httpx, "get", denied)
    with pytest.raises(Exception) as exc:
        gateway.identity("expired-test-session")
    assert getattr(exc.value, "status_code", 0) == 401
    assert len(times) == 1
