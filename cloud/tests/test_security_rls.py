"""Phase 3 database least-privilege tests using the disposable PG fixture.

All new migration files are loaded into ephemeral local PostgreSQL, not the
connected AutoClip Supabase project. Simulated JWT subjects are dummy users.
"""

from uuid import uuid4

import psycopg
import pytest


def test_media_deletion_and_cross_account_render_links(pg, tenants):
    owner, other = tenants
    own_project, foreign_project = uuid4(), uuid4()
    job, recording, filled, empty = (uuid4() for _ in range(4))
    admin = pg[0]

    with psycopg.connect(admin) as db:
        db.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status)"
            " values(%s,%s,'owner','podcast','draft'),"
            "(%s,%s,'unrelated','podcast','draft')",
            (own_project, owner, foreign_project, other),
        )
        db.execute(
            "insert into public.autoclip_jobs"
            "(id,user_id,request_id,signature,capability,funding,payload,reserved_credits)"
            " values(%s,%s,%s,'unique-sig','runpod-podcast','company','{}',0)",
            (job, owner, uuid4()),
        )
        # The newly applied composite FK requires both job_id and user_id.
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "insert into public.autoclip_project_render_links"
                "(user_id,project_id,job_id) values(%s,%s,%s)",
                (other, foreign_project, job),
            )
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "insert into public.autoclip_thumbnail_jobs"
                "(user_id,project_id,job_id) values(%s,%s,%s)",
                (other, foreign_project, job),
            )
        db.execute(
            "insert into public.autoclip_project_render_links"
            "(user_id,project_id,job_id) values(%s,%s,%s)",
            (owner, own_project, job),
        )
        db.execute(
            "insert into public.autoclip_project_recordings"
            "(id,user_id,project_id,name,storage_path,media_type,size_bytes,"
            "duration_seconds,width,height,audio_count)"
            " values(%s,%s,%s,'camera',%s,'video',100,60,1920,1080,0)",
            (recording, owner, own_project, f"{owner}/uploads/{uuid4()}.mp4"),
        )
        db.execute(
            "insert into public.autoclip_podcast_inputs"
            "(id,user_id,project_id,kind,label,recording_id)"
            " values(%s,%s,%s,'camera','camera',%s)",
            (filled, owner, own_project, recording),
        )
        db.execute(
            "insert into public.autoclip_podcast_inputs"
            "(id,user_id,project_id,kind,label)"
            " values(%s,%s,%s,'microphone','empty')",
            (empty, owner, own_project),
        )

    with psycopg.connect(admin, autocommit=True) as db:
        db.execute("set role authenticated")
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(owner),))
        assert db.execute("select count(*) from public.autoclip_projects").fetchone()[0] == 1
        # A direct browser delete cannot orphan existing private media.
        assert (
            db.execute("delete from public.autoclip_podcast_inputs where id=%s", (filled,)).rowcount
            == 0
        )
        # Empty input slots remain editable in the existing frontend.
        assert (
            db.execute("delete from public.autoclip_podcast_inputs where id=%s", (empty,)).rowcount
            == 1
        )
        for table, key in (
            ("autoclip_projects", own_project),
            ("autoclip_project_recordings", recording),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                db.execute(f"delete from public.{table} where id=%s", (key,))
        db.execute("select set_config('request.jwt.claim.sub',%s,false)", (str(other),))
        assert (
            db.execute(
                "select count(*) from public.autoclip_projects where id=%s", (own_project,)
            ).fetchone()[0]
            == 0
        )
