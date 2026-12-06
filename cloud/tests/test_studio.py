"""Multitrack Studio: access isolation, input validation, and source-clock edits."""

from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from cloud.app import app
from cloud.music import BEDS, listings
from cloud.studio import path_ok
from cloud.worker.studio import manual_segments


def test_recording_paths_stay_inside_owner_uploads():
    u = uuid4()
    file = uuid4()
    assert path_ok(f"{u}/uploads/{file}.mp4", u)
    assert path_ok(f"{u}/uploads/{file}.wav", u)
    assert not path_ok(f"{uuid4()}/uploads/{file}.mp4", u)
    assert not path_ok(f"{u}/outputs/{file}.mp4", u)
    assert not path_ok(f"{u}/uploads/../../secret.mp4", u)
    assert not path_ok(f"{u}/uploads/video.mp4", u)
    assert not path_ok(f"{u}/uploads/{file}.txt", u)


def test_worker_rejects_invalid_multitrack_edits():
    cam = str(uuid4())
    inputs = [{"id": cam, "width": 1920}]
    doc = {
        "version": 1,
        "tracks": [
            {
                "id": cam,
                "kind": "video",
                "actions": [
                    {"start": 0, "end": 5, "source_start": 11},
                    {"start": 5, "end": 8, "source_start": 21},
                ],
            }
        ],
    }
    assert manual_segments(doc, inputs, 60) == [(330, 480, cam), (630, 720, cam)]
    with pytest.raises(ValueError, match="gaps"):
        manual_segments(
            {
                "version": 1,
                "tracks": [
                    {
                        "id": cam,
                        "kind": "video",
                        "actions": [{"start": 3, "end": 5, "source_start": 0}],
                    }
                ],
            },
            inputs,
            60,
        )
    with pytest.raises(ValueError, match="unknown camera"):
        manual_segments(
            {
                "version": 1,
                "tracks": [
                    {
                        "id": str(uuid4()),
                        "kind": "video",
                        "actions": [{"start": 0, "end": 5, "source_start": 0}],
                    }
                ],
            },
            inputs,
            60,
        )
    with pytest.raises(ValueError):
        manual_segments(
            {
                "version": 1,
                "tracks": [
                    {
                        "id": cam,
                        "kind": "video",
                        "actions": [{"start": 0, "end": 8, "source_start": 55}],
                    }
                ],
            },
            inputs,
            60,
        )


def test_pro_music_collection_is_deterministic_and_paid_only():
    assert not listings("regular")
    assert not listings("free")
    assert {v["id"] for v in listings("pro")} == set(BEDS)
    assert len(listings("business")) == 3


def test_studio_routes_require_bearer():
    client = TestClient(app)
    for method, path in [
        ("POST", f"/v1/studio/projects/{uuid4()}/recordings"),
        ("GET", f"/v1/studio/projects/{uuid4()}/quote"),
        ("POST", f"/v1/studio/projects/{uuid4()}/render"),
        ("GET", f"/v1/studio/projects/{uuid4()}/highlights/quote"),
        ("GET", f"/v1/studio/recordings/{uuid4()}/preview"),
    ]:
        response = client.request(method, path, json={})
        assert response.status_code in (401, 403), (method, path, response.text)


def test_pro_timeline_rls_guards_client_read_write(pg, tenants):
    owner, other = tenants
    admin, _ = pg
    project = uuid4()
    with psycopg.connect(admin) as db:
        db.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status) values(%s,%s,'Studio','podcast','draft')",
            (project, owner),
        )
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(owner),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute(
                "insert into public.autoclip_project_timelines"
                "(project_id,user_id,document,revision) values(%s,%s,%s,1)",
                (
                    project,
                    owner,
                    psycopg.types.json.Jsonb({"version": 1, "tracks": [], "captions": []}),
                ),
            )
        assert (
            db.execute("select count(*) from public.autoclip_project_timelines").fetchone()[0] == 0
        )
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(other),))
        assert (
            db.execute("select count(*) from public.autoclip_project_timelines").fetchone()[0] == 0
        )
        db.execute("reset role")
    with psycopg.connect(admin) as db:
        db.execute(
            "insert into public.autoclip_project_timelines"
            "(project_id,user_id,document,revision) values(%s,%s,%s,1)",
            (
                project,
                owner,
                psycopg.types.json.Jsonb({"version": 1, "tracks": [], "captions": []}),
            ),
        )
        db.execute(
            "update public.autoclip_accounts set tier='pro',"
            "paid_until=now()+interval '10 days' where user_id=%s",
            (owner,),
        )
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(owner),))
        assert (
            db.execute("select count(*) from public.autoclip_project_timelines").fetchone()[0] == 1
        )
        db.execute(
            "update public.autoclip_project_timelines set revision=revision+1 where project_id=%s",
            (project,),
        )
        assert (
            db.execute("select revision from public.autoclip_project_timelines").fetchone()[0] == 2
        )
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(other),))
        assert (
            db.execute("select count(*) from public.autoclip_project_timelines").fetchone()[0] == 0
        )


def test_profile_assets_owned_and_no_public_tables(pg, tenants):
    owner, other = tenants
    admin, _ = pg
    profile = uuid4()
    with psycopg.connect(admin) as db:
        db.execute(
            "insert into public.autoclip_profiles(id,user_id,name)values(%s,%s,'Test creator')",
            (profile, owner),
        )
    with psycopg.connect(admin, autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(other),))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            db.execute("select * from autoclip_private.production_assets")
