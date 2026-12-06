"""Crash-safe YouTube scheduling: no duplicate uploads after worker interruption."""

from uuid import uuid4

import psycopg

from cloud import publishing, store


def test_claim_uses_unique_clip_title_and_recovers_stale_uploads(pg, tenants):
    owner = tenants[0]
    project, clip, export = uuid4(), uuid4(), uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status)"
            " values(%s,%s,'Long recording','clips','completed')",
            (project, owner),
        )
        admin.execute(
            "insert into public.autoclip_clips"
            "(id,user_id,project_id,title,start_seconds,end_seconds,status)"
            " values(%s,%s,%s,'Unique highlight 2',25,48,'exported')",
            (clip, owner, project),
        )
        admin.execute(
            "insert into public.autoclip_exports"
            "(id,user_id,project_id,clip_id,storage_path,metadata)"
            " values(%s,%s,%s,%s,%s,%s)",
            (
                export,
                owner,
                project,
                clip,
                f"{owner}/outputs/{uuid4()}.mp4",
                psycopg.types.json.Jsonb({"title": "Unique highlight 2"}),
            ),
        )
    with store.connection() as db:
        queue_id = db.execute(
            "insert into public.autoclip_upload_queue"
            "(user_id,export_id,platform,status,scheduled_at,privacy)"
            " values(%s,%s,'youtube','scheduled',now()-interval '1 minute','private') returning id",
            (owner, export),
        ).fetchone()["id"]
    claimed = publishing.claim()
    assert claimed["id"] == queue_id
    assert claimed["title"] == "Unique highlight 2"
    with store.connection() as db:
        in_progress = db.execute(
            "select status,claimed_at from public.autoclip_upload_queue where id=%s",
            (queue_id,),
        ).fetchone()
        assert in_progress["status"] == "publishing"
        assert in_progress["claimed_at"] is not None
        # Simulate a hard worker crash hours after a possibly accepted upload.
        db.execute(
            "update public.autoclip_upload_queue "
            "set claimed_at=now()-interval '5 hours' where id=%s",
            (queue_id,),
        )
    assert publishing.reconcile_stale() == 1
    with store.connection() as db:
        status = db.execute(
            "select status,last_error from public.autoclip_upload_queue where id=%s",
            (queue_id,),
        ).fetchone()
        assert status["status"] == "review"
        assert "YouTube Studio" in status["last_error"]
    assert publishing.reconcile_stale() == 0
    # The queue never automatically resubmits an ambiguous upload.
    assert publishing.claim() is None
