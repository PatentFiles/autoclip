from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cloud import app, gateway, production, store
from cloud.core import Order


def test_private_assets_catalog_and_snapshot_are_isolated(pg, tenants, monkeypatch):
    operator, customer = tenants
    monkeypatch.setenv("AUTOCLIP_CATALOG_ADMIN_IDS", str(operator))
    monkeypatch.setenv("CREDITS_RUNPOD_PODCAST", "1")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1")
    own = [operator]
    app.app.dependency_overrides[app.user] = lambda: own[0]
    monkeypatch.setattr(
        gateway, "signed", lambda path, **kw: ("https://example.invalid/" + path, "fake")
    )
    try:
        with TestClient(app.app) as client, psycopg.connect(pg[0], autocommit=True) as admin:

            def register(uid, kind, title, shared=False, size=160):
                path = f"{uid}/uploads/{uuid4()}.wav"
                admin.execute(
                    (
                        "insert into storage.objects values "
                        "('autoclip-media',%s,jsonb_build_object('size',%s::bigint))"
                    ),
                    (path, size),
                )
                data = {"path": path, "kind": kind, "name": title, "shared": shared}
                return client.post("/v1/production/assets", json=data), path

            shared, shared_path = register(operator, "music", "Catalog bed", True)
            private, _ = register(operator, "music", "Private session")
            assert shared.status_code == private.status_code == 201
            own[0] = customer
            assert [r["id"] for r in client.get("/v1/production").json()["assets"]] == [
                shared.json()["id"]
            ]
            assert (
                client.get("/v1/production/assets/" + private.json()["id"] + "/preview").status_code
                == 404
            )
            assert (
                client.get("/v1/production/assets/" + shared.json()["id"] + "/preview")
                .json()["url"]
                .endswith(shared_path)
            )
            assert register(customer, "music", "Cannot publish catalog", True)[0].status_code == 403
            assert register(operator, "music", "Cannot steal owner upload")[0].status_code == 422
            assert register(customer, "intro", "Oversize", size=130 << 20)[0].status_code == 422
            intro, intro_path = register(customer, "intro", "Channel theme")
            assert intro.status_code == 201
            data = {
                "make_default": True,
                "mix": {"music": shared.json()["id"], "intro": intro.json()["id"], "gain_db": -27},
            }
            assert (
                client.post(
                    "/v1/production/presets", json={"mix": {"intro": shared.json()["id"]}}
                ).status_code
                == 422
            )
            assert (
                client.post(
                    "/v1/production/presets", json={"mix": {"music": private.json()["id"]}}
                ).status_code
                == 404
            )
            preset = client.post("/v1/production/presets", json=data)
            assert preset.status_code == 200, preset.text
            pid = preset.json()["id"]
            assert client.get("/v1/production").json()["default"]["id"] == pid
            assert client.post("/v1/production/presets", json=data).json()["id"] == pid
            with store.connection() as db:
                value = production.snapshot(db, customer, pid)
                assert value == {
                    "intro": {"path": intro_path, "size_bytes": 160},
                    "music": {"path": shared_path, "size_bytes": 160},
                    "gain_db": -27,
                }
                manifest = production.worker_manifest(value, gateway.signed)
                assert (
                    manifest["music"]["url"].endswith(shared_path)
                    and "path" not in manifest["music"]
                )
                with pytest.raises(HTTPException):
                    production.snapshot(db, operator, pid)
                request = Order(
                    request_id=uuid4(),
                    funding="company",
                    capability="runpod-podcast",
                    seconds=3,
                    production_preset_id=pid,
                    source_path=intro_path,
                )
                job = store.reserve(db, customer, request, True)
                assert job["payload"]["production"] == value
            assert (
                client.post(
                    "/v1/production/presets", json={"make_default": True, "mix": {}}
                ).status_code
                == 200
            )
            with store.connection() as db:
                again = store.reserve(db, customer, request, True)
                assert again["id"] == job["id"] and again["payload"]["production"] == value
            own[0] = operator
            assert client.get("/v1/production").json()["default"] is None
            assert (
                client.get("/v1/production/assets/" + intro.json()["id"] + "/preview").status_code
                == 404
            )
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                psycopg.connect(pg[0]) as db,
            ):
                db.execute("set role authenticated")
                db.execute("select * from autoclip_private.production_assets")
    finally:
        app.app.dependency_overrides.pop(app.user, None)
