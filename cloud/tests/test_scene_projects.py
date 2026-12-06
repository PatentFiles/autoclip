"""Scene animation must be a real, paid, owner-scoped RunPod pipeline.

Only Supabase Auth/Storage and media probing are intercepted, not database
routing, price reservation, project linkage or job validation.
"""

from __future__ import annotations

from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient

from cloud import store, studio
from cloud.app import app


def test_scene_project_has_real_quote_and_render_job(pg, tenants, monkeypatch):
    owner, other = tenants
    project, source = uuid4(), uuid4()
    source_path = f"{owner}/uploads/{source}.mp4"
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects (id,user_id,title,kind,status,settings)"
            " values(%s,%s,'Neon-lit street','video','draft',%s)",
            (
                project,
                owner,
                psycopg.types.json.Jsonb(
                    {
                        "scene_prompt": (
                            "Animate the camera moving through a neon-lit alley "
                            "in cinematic detail."
                        ),
                        "scene_seconds": 5,
                        "scene_aspect": "16:9",
                    }
                ),
            ),
        )
        admin.execute(
            "insert into public.autoclip_sources"
            "(user_id,project_id,title,source_type,storage_path)"
            " values(%s,%s,'Source scene','upload',%s)",
            (owner, project, source_path),
        )
        admin.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (source_path,),
        )
    monkeypatch.setenv("RUNPOD_GENERATION_ENDPOINT_ID", "test-wan")
    monkeypatch.setenv("RUNPOD_API_KEY", "private-test-token")
    monkeypatch.setenv("CREDITS_RUNPOD_SCENE", "2")
    monkeypatch.setattr("cloud.gateway.identity", lambda *_args: str(owner))
    monkeypatch.setattr(
        studio,
        "probe",
        lambda _path: {
            "duration_seconds": 12,
            "media_type": "video",
            "width": 1280,
            "height": 720,
        },
    )
    client = TestClient(app)
    target = f"/v1/studio/projects/{project}/scene"
    estimate = client.get(target + "/quote", headers={"Authorization": "Bearer owner"})
    assert estimate.status_code == 200, estimate.text
    assert estimate.json()["credits"] == 10
    assert estimate.json()["duration_seconds"] == 5
    request_id = uuid4()
    render = client.post(
        target + "/render",
        headers={"Authorization": "Bearer owner"},
        json={"request_id": str(request_id), "max_credits": 10},
    )
    assert render.status_code == 202, render.text
    job_id = render.json()["job_id"]
    with store.connection() as db:
        task = db.execute(
            "select capability,user_id,status,payload,reserved_credits "
            "from public.autoclip_jobs where id=%s",
            (job_id,),
        ).fetchone()
        assert task["capability"] == "runpod-scene"
        assert task["status"] == "queued"
        assert task["user_id"] == owner
        assert task["payload"]["source_path"] == source_path
        assert task["reserved_credits"] == 10
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_project_render_links "
                "where project_id=%s and job_id=%s and user_id=%s",
                (project, job_id, owner),
            ).fetchone()["n"]
            == 1
        )
        # The server only queues a genuine worker job. No fabricated export
        # is created until the RunPod signed output actually exists.
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports where project_id=%s",
                (project,),
            ).fetchone()["n"]
            == 0
        )
