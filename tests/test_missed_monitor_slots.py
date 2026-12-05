"""A late desktop must not replay yesterday's public publishing queue on wake."""

from datetime import UTC, datetime, timedelta

from autoclip.api import channel_monitor as mon
from autoclip.api import deliveries, google, monitor_delivery, publishing, studio
from autoclip.db import connection, store
from autoclip.db.models import Clip, Export, Job, Source


def prepare(tmp, count):
    mon.init()
    owner = studio.active_profile()
    store.create_source(Source("src", "upload", str(tmp / "source.mp4")))
    store.create_job(Job("proj", "src", status="done"))
    clips = [Clip("c" + str(i), "proj", i, i + 1, title="clip" + str(i)) for i in range(count)]
    store.replace_clips("proj", clips)
    for c in clips:
        path = tmp / (c.id + ".mp4")
        path.write_bytes(b"simulated export")
        store.create_export(Export("e" + c.id, c.id, str(path)))
    return owner


def connections(pid):
    return [
        {
            "id": name,
            "external": name,
            "platform": "youtube",
            "connector": "google",
            "label": name,
            "key": pid + ":google:" + name,
            "profile_id": pid,
        }
        for name in ("one", "two", "manual")
    ]


def enroll(pid, cid, when, destinations, *, origin="monitor", legacy=False):
    targets = [pid + ":google:" + a for a in destinations]
    draft = publishing.Draft(
        ids=[cid],
        exports={cid: "e" + cid},
        assignments={cid: targets},
        options={k: {"privacy": "private", "made_for_kids": False} for k in targets},
        first=when.replace(tzinfo=None).isoformat(),
        timezone="UTC",
    )
    stamp = when.isoformat()
    # Real commit first with an acceptable future time then emulate sleeping past it.
    future = datetime.now(UTC) + timedelta(hours=2)
    add = draft.model_copy(update={"first": future.replace(tzinfo=None).isoformat()})
    rows, digest = deliveries.build_plan(pid, add)
    deliveries.commit_schedule(pid, deliveries.Schedule(draft=add, digest=digest), origin=origin)
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET due=? WHERE export_id=? AND due=?",
            (stamp, "e" + cid, rows[0]["due"]),
        )
        if origin == "monitor":
            db.execute(
                "INSERT INTO youtube_slots VALUES(?,?,?,?,?,'scheduled','')",
                (pid, stamp, cid, "e" + cid, draft.model_dump_json()),
            )
        if legacy:
            db.execute(
                "UPDATE studio_deliveries SET payload=json_remove(payload,'$.origin') "
                "WHERE due=? AND export_id=?",
                (stamp, "e" + cid),
            )
    return draft


def test_wake_holds_missed_and_superseded_slots_manual_and_archive_unchanged(
    tmp_path, initialised_db, monkeypatch
):
    pid = prepare(tmp_path, 5)
    monkeypatch.setattr(studio, "destinations", connections)
    now = datetime.now(UTC)
    early = now - timedelta(days=1)
    enroll(pid, "c0", early, ["one", "two"], legacy=True)
    enroll(
        pid, "c0", early, ["manual"], origin="manual"
    )  # same export and time as grandfathered reservation
    enroll(pid, "c1", now - timedelta(minutes=3), ["one"])
    enroll(pid, "c2", now - timedelta(minutes=1), ["one", "two"])
    enroll(pid, "c3", early, ["manual"], origin="archive")
    enroll(pid, "c4", early, ["one"], origin="manual")
    sent = []
    monkeypatch.setattr(
        google,
        "deliver",
        lambda pid, ch, media, *_: sent.append((media.name, ch)) or {"id": "receipt"},
    )
    while deliveries.run_one():
        pass
    assert sorted(sent) == sorted(
        [
            ("c0.mp4", "manual"),
            ("c2.mp4", "one"),
            ("c2.mp4", "two"),
            ("c3.mp4", "manual"),
            ("c4.mp4", "one"),
        ]
    )
    history = deliveries.history(pid)
    assert len([r for r in history if r["status"] == "missed_slot"]) == 3
    assert not deliveries.run_one()


def test_explicit_replan_skips_prior_accepted_ambiguous_and_cancelled_destinations(
    tmp_path, initialised_db, monkeypatch
):
    pid = prepare(tmp_path, 2)
    monkeypatch.setattr(studio, "destinations", connections)
    now = datetime.now(UTC)
    stamp = (now - timedelta(hours=2)).isoformat()
    draft = enroll(pid, "c0", datetime.fromisoformat(stamp), ["one", "two", "manual"])
    enroll(pid, "c1", now - timedelta(hours=1), ["one", "two"])
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET status='submitted',remote_id='accepted' "
            "WHERE channel='two' AND export_id='ec0'"
        )
        db.execute(
            "UPDATE studio_deliveries SET status='check_account' "
            "WHERE channel='manual' AND export_id='ec0'"
        )
        db.execute(
            "UPDATE studio_deliveries SET status='cancelled' "
            "WHERE channel='two' AND export_id='ec1'"
        )
        monitor_delivery.hold_due(db, now)
    times = [(now + timedelta(hours=x)).strftime("%H:%M") for x in (1, 2)]
    policy = mon.Policy(
        enabled=True,
        publish=True,
        channels=["UC" + "a" * 22],
        timezone="UTC",
        release_times=times,
        destinations=list(draft.options),
        options=draft.options,
    )
    monkeypatch.setattr(mon, "rule", lambda p: (policy, {}))
    assert mon.replan_missed(pid)["replanned"] == 2
    assert mon.replan_missed(pid)["replanned"] == 0
    rows = deliveries.history(pid)
    queued = [r for r in rows if r["status"] == "queued"]
    assert len(queued) == 2 and len({r["due"] for r in queued}) == 2
    assert all(r["channel"] == "one" and datetime.fromisoformat(r["due"]) > now for r in queued)
    assert sum(r["status"] == "submitted" for r in rows) == 1
    assert sum(r["status"] == "check_account" for r in rows) == 1
    assert not deliveries.run_one()


def test_stale_reservation_without_an_outbox_waits_for_explicit_replan(
    initialised_db, tmp_path, monkeypatch
):
    pid = prepare(tmp_path, 1)
    monkeypatch.setattr(studio, "destinations", connections)
    before = datetime.now(UTC) - timedelta(hours=3)
    draft = enroll(pid, "c0", before, ["one"])
    with connection() as db:
        db.execute("UPDATE youtube_slots SET state='pending'")
        db.execute("DELETE FROM studio_deliveries")
    mon.dispatch(
        pid, "youtube_slots", {"clip_id": "c0", "export_id": "ec0"}, before.isoformat(), draft
    )
    with connection() as db:
        assert db.execute("SELECT state FROM youtube_slots").fetchone()[0] == "missed"
        assert db.execute("SELECT count(*) FROM studio_deliveries").fetchone()[0] == 0
    assert not deliveries.run_one()


def test_failed_replan_keeps_only_unsent_targets_across_retries(
    initialised_db, tmp_path, monkeypatch
):
    pid = prepare(tmp_path, 1)
    monkeypatch.setattr(studio, "destinations", connections)
    now = datetime.now(UTC)
    draft = enroll(pid, "c0", now - timedelta(hours=3), ["one", "two"])
    with connection() as db:
        db.execute(
            "UPDATE studio_deliveries SET status='submitted',remote_id='accepted' "
            "WHERE channel='two'"
        )
        monitor_delivery.hold_due(db, now)
    policy = mon.Policy(
        enabled=True,
        publish=True,
        channels=["UC" + "a" * 22],
        timezone="UTC",
        release_times=[(now + timedelta(hours=2)).strftime("%H:%M")],
        destinations=list(draft.options),
        options=draft.options,
    )
    monkeypatch.setattr(mon, "rule", lambda p: (policy, {}))
    monkeypatch.setattr(studio, "destinations", lambda _: [])
    assert mon.replan_missed(pid)["replanned"] == 0
    mon.replan(pid)  # Replan blocked should leave the narrowed held reservation alone.
    with connection() as db:
        assert db.execute("SELECT state FROM youtube_slots").fetchone()[0] == "missed"
    monkeypatch.setattr(studio, "destinations", connections)
    assert mon.replan_missed(pid)["replanned"] == 1
    queued = [r for r in deliveries.history(pid) if r["status"] == "queued"]
    assert [r["channel"] for r in queued] == ["one"]
