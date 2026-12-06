"""Paid worker receipt integrity and atomic project finalization regression tests."""

from __future__ import annotations

from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb

from cloud import providers, store
from cloud.receipts import InvalidMediaReceipt, validated_studio_receipt


def manifest(camera):
    return {"recordings": [{"id": str(camera), "media_type": "video"}]}


def worker_receipt(camera, **changes):
    result = {
        "source_seconds": 60.0,
        "duration": 56.0,
        "kind": "video",
        "shots": 1,
        "captions_status": "generated",
        "edit_segments": [
            {
                "id": "shot-00000",
                "camera_id": str(camera),
                "start": 0.0,
                "end": 56.0,
                "source_start": 0.0,
            }
        ],
        "waveforms": {str(camera): [0.05, 0.45, 0.9]},
        "captions": [{"id": "auto-001", "start": 1.1, "end": 2.0, "text": "Hello, world."}],
    }
    result.update(changes)
    return result


def test_valid_receipt_retains_edit_metadata():
    camera = uuid4()
    receipt = validated_studio_receipt(worker_receipt(camera), manifest(camera), 60)
    assert receipt["duration"] == 56.0
    assert receipt["edit_segments"][0]["camera_id"] == str(camera)
    assert receipt["captions"][0]["text"] == "Hello, world."
    assert receipt["waveforms"][str(camera)][1] == 0.45


@pytest.mark.parametrize(
    "changes",
    [
        {"duration": float("nan")},
        {"duration": 999999999.0},
        {"source_seconds": 90},
        {"kind": "<script>"},
        {"shots": True},
        {"captions": [{"id": "x", "start": 1, "end": 2, "text": "x" * 501}]},
        {
            "edit_segments": [
                {"id": "x", "start": 0, "end": 1, "source_start": 0, "camera_id": str(uuid4())}
            ]
        },
        {"waveforms": {str(uuid4()): [1]}},
    ],
)
def test_reject_malformed_paid_media_receipts(changes):
    camera = uuid4()
    with pytest.raises(InvalidMediaReceipt):
        validated_studio_receipt(worker_receipt(camera, **changes), manifest(camera), 60)


def test_provider_poll_keeps_metadata_but_rejects_missing_edit(monkeypatch):
    camera, owner, jid = uuid4(), uuid4(), uuid4()
    monkeypatch.setenv("RUNPOD_PODCAST_ENDPOINT", "test-podcast")
    job = {
        "capability": "runpod-podcast",
        "provider_id": "runpodjob01",
        "user_id": owner,
        "id": jid,
        "payload": {"seconds": 60, "studio": manifest(camera)},
    }
    success = {
        "status": "COMPLETED",
        "output": {"path": providers.outpath(job), **worker_receipt(camera)},
    }

    def respond(_request):
        return httpx.Response(200, json=success)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        receipt = providers.poll(client, job, "fake-provider-key")
        assert receipt["path"] == providers.outpath(job)
        assert receipt["captions"][0]["text"] == "Hello, world."
        assert receipt["edit_segments"][0]["end"] == 56
        success["output"] = {"path": providers.outpath(job), "source_seconds": 60.0}
        with pytest.raises(providers.Rejected, match="receipt validation"):
            providers.poll(client, job, "fake-provider-key")


def test_settlement_persists_a_verifiable_project_and_timeline(pg, tenants):
    """Run the actual database-backed flow against the disposable test cluster."""
    owner = tenants[0]
    project_id, camera_id, job_id = uuid4(), uuid4(), uuid4()
    path = f"{owner}/outputs/{job_id}.mp4"

    with psycopg.connect(pg[0]) as db:
        db.execute(
            "update public.autoclip_accounts set tier='pro',"
            "paid_until=now()+interval '30 days',credits_available=18,credits_reserved=2 "
            "where user_id=%s",
            (owner,),
        )
        db.execute(
            "insert into public.autoclip_projects "
            "(id,user_id,title,kind,status) values(%s,%s,'Secure episode','podcast','queued')",
            (project_id, owner),
        )
        db.execute(
            "insert into public.autoclip_podcast_episodes "
            "(user_id,project_id,title,status) values(%s,%s,'Secure episode','queued')",
            (owner, project_id),
        )
        db.execute(
            "insert into public.autoclip_project_recordings "
            "(id,user_id,project_id,name,storage_path,media_type,size_bytes,"
            "duration_seconds,width,height,audio_count)"
            " values(%s,%s,%s,'Camera 1',%s,'video',1000,60,1280,720,1)",
            (camera_id, owner, project_id, f"{owner}/uploads/{uuid4()}.mp4"),
        )
        db.execute(
            "insert into public.autoclip_jobs "
            "(id,user_id,request_id,signature,capability,funding,payload,status,reserved_credits)"
            " values(%s,%s,%s,'studio-test','runpod-podcast','company',%s,'running',2)",
            (job_id, owner, uuid4(), Jsonb({"seconds": 60})),
        )
        db.execute(
            "insert into public.autoclip_project_render_links "
            "(user_id,project_id,job_id) values(%s,%s,%s)",
            (owner, project_id, job_id),
        )

    with store.connection() as db:
        settled = store.settle(
            db,
            job_id,
            True,
            result={
                "path": path,
                **worker_receipt(camera_id),
            },
        )
        assert settled["status"] == "completed"
        assert settled["charged_credits"] == 2
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports "
                "where user_id=%s and project_id=%s",
                (owner, project_id),
            ).fetchone()["n"]
            == 1
        )
        timeline = db.execute(
            "select document from public.autoclip_project_timelines "
            "where user_id=%s and project_id=%s",
            (owner, project_id),
        ).fetchone()
        assert timeline and timeline["document"]["captions"][0]["text"] == "Hello, world."
        again = store.settle(
            db,
            job_id,
            True,
            result={
                "path": path,
                **worker_receipt(camera_id),
            },
        )
        assert again["status"] == "completed"
        assert (
            db.execute(
                "select count(*) as n from public.autoclip_exports where project_id=%s",
                (project_id,),
            ).fetchone()["n"]
            == 1
        )
