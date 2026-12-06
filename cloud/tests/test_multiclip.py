"""Paid clipping regressions: real RunPod receipt, exact paths, credits, exports.

The provider transport is an isolated in-memory HTTP endpoint; all billing and
project persistence uses the real disposable PostgreSQL fixture.
"""

from __future__ import annotations

from uuid import uuid4

import httpx
import psycopg
import pytest

from cloud import providers, store
from cloud.core import Order


def clip_payload(uid, jid, count=3, delivered=2):
    paths = [f"{uid}/outputs/{jid}.mp4"] + [
        f"{uid}/outputs/{jid}-{n}.mp4" for n in range(2, delivered + 1)
    ]
    return {
        "path": paths[0],
        "source_seconds": 124.0,
        "clip_count": delivered,
        "clips": [
            {
                "path": path,
                "title": f"Moment {n}",
                "start_seconds": (n - 1) * 35.0,
                "end_seconds": (n - 1) * 35.0 + 27.0,
            }
            for n, path in enumerate(paths, 1)
        ],
    }


def clip_job(uid, jid, count=3):
    return {
        "id": jid,
        "user_id": uid,
        "capability": "runpod-clip",
        "provider_id": "runpod-accepted-1",
        "payload": {"seconds": 180, "max_clips": count},
    }


def test_provider_accepts_all_verified_highlights(monkeypatch):
    owner, jid = uuid4(), uuid4()
    job = clip_job(owner, jid)
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "private-clipping-worker")
    response = {"status": "COMPLETED", "output": clip_payload(owner, jid)}

    def reply(_request):
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(reply)) as client:
        actual = providers.poll(client, job, "fake-private-key")
    assert actual["clip_count"] == 2
    assert len(actual["clips"]) == 2
    assert actual["clips"][1]["path"] == f"{owner}/outputs/{jid}-2.mp4"


@pytest.mark.parametrize(
    "corruption", ["wrong_owner", "duplicate", "missing", "count", "nan", "extra"]
)
def test_provider_fails_closed_on_false_or_foreign_clips(monkeypatch, corruption):
    owner, jid = uuid4(), uuid4()
    job = clip_job(owner, jid)
    result = clip_payload(owner, jid)
    if corruption == "wrong_owner":
        result["clips"][1]["path"] = f"{uuid4()}/outputs/{jid}-2.mp4"
    elif corruption == "duplicate":
        result["clips"][1]["path"] = result["clips"][0]["path"]
    elif corruption == "missing":
        result.pop("clips")
    elif corruption == "count":
        result["clip_count"] = 3
    elif corruption == "nan":
        result["clips"][1]["start_seconds"] = "NaN"
    elif corruption == "extra":
        result["clips"][1]["end_seconds"] = 9_999_999

    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "private-clipping-worker")
    with (
        httpx.Client(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(200, json={"status": "COMPLETED", "output": result})
            )
        ) as client,
        pytest.raises(providers.Rejected),
    ):
        providers.poll(client, job, "fake-private-key")


def test_settlement_refunds_missing_candidates_and_persists_two_real_exports(
    pg, tenants, monkeypatch
):
    owner = tenants[0]
    project = uuid4()
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1.5")
    order = Order(
        request_id=uuid4(),
        capability="runpod-clip",
        funding="company",
        youtube_video_id="12345678901",
        seconds=180,
        max_clips=3,
    )
    # The public project is created through owner privileges, never via the
    # restricted private billing role. Use the isolated test-cluster admin to seed.
    with psycopg.connect(pg[0]) as db:
        db.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status) "
            "values(%s,%s,'Clipping test','clips','queued')",
            (project, owner),
        )
    with store.connection() as db:
        reserved = store.reserve(db, owner, order, True)
        assert reserved["reserved_credits"] == 7  # ceil(3 * 1.5), plus 2 candidates
        db.execute(
            "insert into public.autoclip_project_render_links(user_id,project_id,job_id) "
            "values(%s,%s,%s)",
            (owner, project, reserved["id"]),
        )
        receipt = clip_payload(owner, reserved["id"], count=3, delivered=2)
        settled = store.settle(db, reserved["id"], True, result=receipt)
        # ceil(ceil(124 / 60) * 1.5)=5, plus one actually created
        assert settled["charged_credits"] == 6
        account = store.account(db, owner)
        assert account["credits_reserved"] == 0
        exported = db.execute(
            "select e.storage_path,e.metadata,c.title,c.start_seconds,c.end_seconds "
            "from public.autoclip_exports e join public.autoclip_clips c on c.id=e.clip_id "
            "where e.project_id=%s order by e.created_at,e.storage_path",
            (project,),
        ).fetchall()
        assert len(exported) == 2
        assert {e["storage_path"] for e in exported} == {
            f"{owner}/outputs/{reserved['id']}.mp4",
            f"{owner}/outputs/{reserved['id']}-2.mp4",
        }
        assert {e["title"] for e in exported} == {"Moment 1", "Moment 2"}
        assert all(e["metadata"]["job_id"] == str(reserved["id"]) for e in exported)
        store.settle(db, reserved["id"], True, result=receipt)
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports where project_id=%s",
                (project,),
            ).fetchone()["n"]
            == 2
        )


def test_dispatch_settles_only_when_every_returned_clip_is_stored(pg, tenants, monkeypatch):
    """Proof that a real RunPod receipt is insufficient without private objects."""

    import psycopg

    from cloud import dispatch

    owner = tenants[0]
    project = uuid4()
    monkeypatch.setenv("RUNPOD_CLIP_ENDPOINT", "private-clipping-worker")
    monkeypatch.setenv("RUNPOD_API_KEY", "isolated-provider-key")
    monkeypatch.setenv("CREDITS_RUNPOD_CLIP", "1.5")
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects"
            "(id,user_id,title,kind,status) values(%s,%s,'Durable highlights','clips','queued')",
            (project, owner),
        )
    with store.connection() as db:
        order = Order(
            request_id=uuid4(),
            capability="runpod-clip",
            funding="company",
            youtube_video_id="12345678901",
            seconds=180,
            max_clips=3,
        )
        job = store.reserve(db, owner, order, True)
        db.execute(
            "insert into public.autoclip_project_render_links(user_id,project_id,job_id)"
            " values(%s,%s,%s)",
            (owner, project, job["id"]),
        )
        db.execute(
            "update public.autoclip_jobs set status='running',"
            "provider_id='receipt-clips',updated_at=now()-interval '3 minutes',"
            "poll_lease_until=null where id=%s",
            (job["id"],),
        )
        # The fixture shares a disposable test database with prior tests.
        db.execute(
            "update public.autoclip_jobs set status='review' where id<>%s "
            "and status in ('queued','running')",
            (job["id"],),
        )
    result = clip_payload(owner, job["id"])
    monkeypatch.setattr(dispatch.providers, "poll", lambda *_args: result)
    # Only the primary object exists at first. No settled invoice or export
    # can be committed from the worker's assertion alone.
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (result["path"],),
        )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200))
    ) as client:
        assert dispatch.tick(client)
    with store.connection() as db:
        attempted = db.execute(
            "select status,charged_credits from public.autoclip_jobs where id=%s",
            (job["id"],),
        ).fetchone()
        assert attempted["status"] in ("running", "review")
        assert attempted["charged_credits"] == 0
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports where project_id=%s",
                (project,),
            ).fetchone()["n"]
            == 0
        )

    # After the second valid, owner-scoped object appears the existing
    # receipt can be reconciled without submitting another paid job.
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,'{}')",
            (result["clips"][1]["path"],),
        )
    with store.connection() as db:
        db.execute(
            "update public.autoclip_jobs set status='running',"
            "updated_at=now()-interval '3 minutes',poll_lease_until=null where id=%s",
            (job["id"],),
        )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _request: httpx.Response(200))
    ) as client:
        assert dispatch.tick(client)
    with store.connection() as db:
        settled = db.execute(
            "select status,charged_credits from public.autoclip_jobs where id=%s",
            (job["id"],),
        ).fetchone()
        assert settled["status"] == "completed"
        assert settled["charged_credits"] == 6
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports where project_id=%s",
                (project,),
            ).fetchone()["n"]
            == 2
        )
