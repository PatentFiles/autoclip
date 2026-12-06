"""Repeated HTTP submissions must not reserve credits or restart finished jobs."""

from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from cloud import store, studio
from cloud.app import app
from cloud.core import Order, quote


def test_highlight_render_replay_does_not_charge_extra_production_twice(pg, tenants, monkeypatch):
    uid = tenants[0]
    project = uuid4()
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status) values(%s,%s,'Safe replay','clips','draft')",
            (project, uid),
        )
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "private-worker")
    monkeypatch.setenv("RUNPOD_API_KEY", "test-private-key")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1")
    monkeypatch.setenv("CREDITS_RUNPOD_PRODUCTION", "1")
    monkeypatch.setattr("cloud.gateway.identity", lambda _bearer: str(uid))
    task = Order(
        request_id=uuid4(),
        capability="runpod-clip",
        funding="company",
        youtube_video_id="abcdefghijk",
        seconds=120,
        max_clips=2,
    )
    # Isolate the user-selected mixer manifest: the request/ledger/DB path
    # remains real. Actual rendered production media is covered by worker tests.
    mix = {"intro": {"path": "private-audio-asset"}}
    monkeypatch.setattr(
        studio,
        "highlight_order",
        lambda db, owner, pid: ({"project_id": project}, task, mix),
    )
    ceiling = quote(task, mix)
    client = TestClient(app)
    data = {"request_id": str(uuid4()), "max_credits": ceiling}
    route = f"/v1/studio/projects/{project}/highlights/render"
    first = client.post(route, json=data, headers={"Authorization": "Bearer owner"})
    assert first.status_code == 202, first.text
    with store.connection() as db:
        before = store.account(db, uid)
        first_state = (before["credits_available"], before["credits_reserved"])
        old_job = db.execute(
            "select id,reserved_credits from public.autoclip_jobs where id=%s",
            (first.json()["job_id"],),
        ).fetchone()
    again = client.post(route, json=data, headers={"Authorization": "Bearer owner"})
    assert again.status_code == 202, again.text
    assert again.json()["job_id"] == first.json()["job_id"]
    with store.connection() as db:
        account = store.account(db, uid)
        assert (account["credits_available"], account["credits_reserved"]) == first_state
        updated = db.execute(
            "select id,reserved_credits from public.autoclip_jobs where id=%s",
            (old_job["id"],),
        ).fetchone()
        assert updated["reserved_credits"] == old_job["reserved_credits"]


def test_scene_render_replay_does_not_reopen_completed_project(pg, tenants, monkeypatch):
    uid = tenants[0]
    project = uuid4()
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status,settings) "
            "values(%s,%s,'Scene replay','video','draft',%s)",
            (
                project,
                uid,
                psycopg.types.json.Jsonb(
                    {
                        "scene_prompt": "Pan across the original scenic panorama naturally.",
                        "scene_seconds": 5,
                        "scene_aspect": "16:9",
                    }
                ),
            ),
        )
        path = f"{uid}/uploads/{uuid4()}.mp4"
        db.execute(
            "insert into public.autoclip_sources(user_id,project_id,source_type,storage_path)"
            " values(%s,%s,'upload',%s)",
            (uid, project, path),
        )
        db.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (path,),
        )
    monkeypatch.setenv("RUNPOD_GENERATION_ENDPOINT_ID", "wan")
    monkeypatch.setenv("RUNPOD_API_KEY", "test-private-key")
    monkeypatch.setenv("CREDITS_RUNPOD_SCENE", "1")
    monkeypatch.setattr("cloud.gateway.identity", lambda _bearer: str(uid))
    monkeypatch.setattr(
        studio, "probe", lambda _path: {"media_type": "video", "duration_seconds": 12}
    )
    route = f"/v1/studio/projects/{project}/scene/render"
    data = {"request_id": str(uuid4()), "max_credits": 5}
    client = TestClient(app)
    headers = {"Authorization": "Bearer owner"}
    first = client.post(route, json=data, headers=headers)
    assert first.status_code == 202, first.text
    with store.connection() as db:
        db.execute(
            "update public.autoclip_jobs set status='completed' where id=%s",
            (first.json()["job_id"],),
        )
        db.execute(
            "update public.autoclip_projects set status='completed' where id=%s",
            (project,),
        )
    second = client.post(route, json=data, headers=headers)
    assert second.status_code == 202
    with store.connection() as db:
        assert (
            db.execute(
                "select status from public.autoclip_projects where id=%s",
                (project,),
            ).fetchone()["status"]
            == "completed"
        )


def test_thumbnail_job_request_id_cannot_be_reused_for_another_project(pg, tenants, monkeypatch):

    uid = tenants[0]
    a, b = uuid4(), uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status)"
            " values(%s,%s,'Cover A','podcast','draft'),(%s,%s,'Cover B','podcast','draft')",
            (a, uid, b, uid),
        )
    monkeypatch.setenv("OPENAI_API_KEY", "only-a-test-key")
    monkeypatch.setenv("OPENAI_IMAGE_MODEL", "gpt-image-1")
    monkeypatch.setenv("CREDITS_OPENAI_THUMBNAIL", "1")
    monkeypatch.setattr("cloud.gateway.identity", lambda _token: str(uid))
    client = TestClient(app)
    body = {
        "request_id": str(uuid4()),
        "max_credits": 1,
        "prompt": "Professional bright photo for a podcast episode thumbnail",
    }
    headers = {"Authorization": "Bearer owner"}
    first = client.post(f"/v1/studio/projects/{a}/thumbnail/generate", headers=headers, json=body)
    assert first.status_code == 202, first.text
    same = client.post(f"/v1/studio/projects/{a}/thumbnail/generate", headers=headers, json=body)
    assert same.status_code == 202
    assert same.json()["job_id"] == first.json()["job_id"]
    different = client.post(
        f"/v1/studio/projects/{b}/thumbnail/generate", headers=headers, json=body
    )
    assert different.status_code == 409
    with store.connection() as db:
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_thumbnail_jobs where job_id=%s",
                (first.json()["job_id"],),
            ).fetchone()["n"]
            == 1
        )
