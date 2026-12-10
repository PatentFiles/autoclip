"""Phase 5 OpenAPI, adverse-input and real migration/security contracts.

The database fixture executes every ordered SQL migration against a disposable
PostgreSQL instance. The current public Supabase is never modified by tests.
"""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

import httpx
import psycopg
import pytest
from autoclip.app import create_app
from fastapi.testclient import TestClient

from cloud import gateway
from cloud.app import app

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_CLOUD_ROUTES = {
    ("get", "/v1/catalog"),
    ("post", "/v1/billing/webhook"),
    ("get", "/v1/integrations/oauth/callback"),
}


def test_all_hosted_api_routes_have_declared_auth_contracts():
    spec = app.openapi()
    routes = [
        (method, path, endpoint)
        for path, operations in spec["paths"].items()
        for method, endpoint in operations.items()
        if method in ("get", "post", "put", "patch", "delete")
    ]
    assert len(routes) >= 40
    public = set()
    for method, path, endpoint in routes:
        if path.startswith("/internal/compute/"):
            assert method == "post"
            assert endpoint.get("security") == [{"CloudWorkerToken": []}]
            continue
        if not path.startswith("/v1/"):
            assert (method, path) in (("get", "/health"), ("get", "/ready"))
            continue
        if endpoint.get("security"):
            worker_route = path.startswith("/v1/compute/devices/{device_id}/") and method == "post"
            expected = "DesktopWorkerToken" if worker_route else "HTTPBearer"
            assert endpoint["security"][0] == {expected: []}
        else:
            public.add((method, path))
    assert public == PUBLIC_CLOUD_ROUTES
    assert len({r[2]["operationId"] for r in routes}) == len(routes)


def test_desktop_and_hosted_openapi_are_independent_and_well_formed():
    desktop = create_app().openapi()
    hosted = app.openapi()
    assert len(desktop["paths"]) >= 150
    assert len(hosted["paths"]) >= 35
    assert "/api/health" in desktop["paths"]
    assert "/v1/billing/webhook" in hosted["paths"]
    assert "/v1/billing/webhook" not in desktop["paths"]
    assert "/api/health" not in hosted["paths"]


@pytest.mark.parametrize(
    "url,body,method",
    [
        ("/v1/jobs", {"capability": "malicious", "funding": "company"}, "POST"),
        (
            "/v1/jobs",
            {"capability": "runpod-clip", "funding": "company", "request_id": "bad"},
            "POST",
        ),
        ("/v1/uploads", {"name": "../malware.exe"}, "POST"),
        ("/v1/uploads", {"name": "filename.mp4.exe"}, "POST"),
        ("/v1/checkout", {"product": "regular", "request_id": "bad-uuid"}, "POST"),
        ("/v1/referrals/invite", {"emails": ["bad"] * 6}, "POST"),
        ("/v1/studio/projects/not-a-uuid/scene/render", {}, "POST"),
    ],
)
def test_invalid_requests_rejected_before_database_access(monkeypatch, url, body, method):
    owner = uuid4()
    monkeypatch.setattr(gateway, "identity", lambda _: str(owner))
    client = TestClient(app)
    resp = client.request(method, url, json=body, headers={"Authorization": "Bearer test-only"})
    assert resp.status_code == 422, (url, resp.status_code, resp.text[:200])
    assert "credential" not in resp.text.lower()


def test_expired_session_is_rejected_by_auth_provider_response(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://auth-verification.example")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "synthetic-client-only-key")

    def expired(*_args, **_kwargs):
        return httpx.Response(
            401, request=httpx.Request("GET", "https://auth-verification.example")
        )

    monkeypatch.setattr(gateway.httpx, "get", expired)
    client = TestClient(app)
    denied = client.get("/v1/account", headers={"Authorization": "Bearer expired-test-token"})
    assert denied.status_code == 401
    assert "Sign in again" in denied.json()["detail"]


def test_auth_provider_network_failure_returns_503_not_user_information(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://auth-verification.example")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "synthetic-client-only-key")

    def unavailable(*_args, **_kwargs):
        raise httpx.ConnectTimeout("temporary fixture network interruption")

    monkeypatch.setattr(gateway.httpx, "get", unavailable)
    client = TestClient(app)
    response = client.get("/v1/account", headers={"Authorization": "Bearer unknown"})
    assert response.status_code == 503
    assert "Account verification is temporarily unavailable" in response.json()["detail"]
    assert "fixture network" not in response.text


def test_every_migration_has_valid_name_and_version_and_is_applied(pg):
    local = sorted((ROOT / "supabase" / "migrations").glob("*.sql"))
    assert len(local) >= 13
    versions = [p.name.split("_", 1)[0] for p in local]
    assert all(v.isdecimal() and len(v) == 14 for v in versions)
    assert versions == sorted(versions)
    assert len(set(versions)) == len(versions)
    with psycopg.connect(pg[0]) as db:
        # pg fixture applies all files in order. Validate selected latest
        # tables and constraints from the actual SQL, not in-memory stubs.
        assert (
            db.execute("select to_regclass('autoclip_private.webhook_events')").fetchone()[0]
            is not None
        )
        assert (
            db.execute("select to_regclass('public.autoclip_upload_queue')").fetchone()[0]
            is not None
        )
        assert (
            db.execute(
                "select exists(select 1 from information_schema.columns "
                "where table_schema='public' and table_name='autoclip_upload_queue' "
                "and column_name='claimed_at')"
            ).fetchone()[0]
            is True
        )


def test_all_owner_table_rls_and_foreign_keys_are_validated(pg):
    with psycopg.connect(pg[0]) as db:
        tables = db.execute(
            "select c.relname,c.relrowsecurity from pg_class c "
            "join pg_namespace n on n.oid=c.relnamespace "
            "where c.relkind='r' and ((n.nspname='public' and c.relname like 'autoclip_%') "
            "or n.nspname='autoclip_private')"
        ).fetchall()
        assert len(tables) >= 35
        assert all(row[1] for row in tables), [row[0] for row in tables if not row[1]]
        invalid = db.execute(
            "select count(*) from pg_constraint "
            "where not convalidated and connamespace in ('public'::regnamespace,"
            "'autoclip_private'::regnamespace)"
        ).fetchone()[0]
        assert invalid == 0
        pair_count = db.execute(
            "select count(*) from pg_constraint where conname in "
            "('autoclip_render_link_job_same_owner','autoclip_thumbnail_job_same_owner')"
        ).fetchone()[0]
        assert pair_count == 2


def test_private_ledgers_and_direct_file_deletion_not_browser_writable(pg):
    with psycopg.connect(pg[0]) as admin:
        for table in (
            "autoclip_projects",
            "autoclip_clips",
            "autoclip_sources",
            "autoclip_project_recordings",
        ):
            assert (
                admin.execute(
                    "select has_table_privilege('authenticated',%s,'delete')",
                    (f"public.{table}",),
                ).fetchone()[0]
                is False
            )
        assert (
            admin.execute(
                "select has_table_privilege('authenticated',"
                "'autoclip_private.webhook_events','select')"
            ).fetchone()[0]
            is False
        )
        assert (
            admin.execute(
                "select has_table_privilege('autoclip_backend','public.autoclip_clips','insert')"
            ).fetchone()[0]
            is True
        )
