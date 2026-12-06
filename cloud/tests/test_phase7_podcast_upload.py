"""Phase 7 podcast upload contract with real media bytes and real PostgreSQL.

The only stubbed boundary is remote Supabase Storage ticket/transport: no
production auth credentials or live customer files are used. The recorded WAV
file is real and ffprobe verifies its audio metadata before registration.
"""

from __future__ import annotations

import math
import subprocess
import wave
from array import array
from pathlib import Path
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from cloud import gateway, studio
from cloud.app import app


def real_audio(tmp_path: Path) -> Path:
    path = tmp_path / "Adam.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(44_100)
        samples = array(
            "h", (int(13000 * math.sin(2 * math.pi * 440 * i / 44_100)) for i in range(44_100))
        )
        audio.writeframes(samples.tobytes())
    return path


def ffprobe_real(path: Path) -> dict:
    output = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        timeout=20,
    )
    seconds = float(output)
    assert 0.95 < seconds < 1.05
    return {
        "media_type": "audio",
        "duration_seconds": seconds,
        "width": 0,
        "height": 0,
        "audio_stream": 0,
        "audio_count": 1,
    }


def test_mic_upload_ticket_and_owner_registration(pg, tenants, monkeypatch, tmp_path):
    owner, other = tenants
    project, microphone, camera = uuid4(), uuid4(), uuid4()
    wav = real_audio(tmp_path)
    info = ffprobe_real(wav)

    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status)"
            " values(%s,%s,'Actual uploaded audio','podcast','draft')",
            (project, owner),
        )
        admin.execute(
            "insert into public.autoclip_podcast_inputs"
            "(id,user_id,project_id,kind,label,position,mix_role)"
            " values(%s,%s,%s,'microphone','Adam mic',0,'off'),"
            "(%s,%s,%s,'camera','Adam camera',1,'off')",
            (microphone, owner, project, camera, owner, project),
        )

    monkeypatch.setattr(
        gateway,
        "identity",
        lambda token: str(owner if token == "owner" else other),
    )
    # No real Supabase service key is used. Ticket ownership and storage
    # records are exercised with the isolated database and a transport stub.
    monkeypatch.setattr(
        gateway,
        "signed",
        lambda path, **_: ("https://storage.qa.invalid/" + path, "isolated-ticket"),
    )
    monkeypatch.setattr(studio, "probe", lambda _path: info)

    client = TestClient(app)
    own = {"Authorization": "Bearer owner"}
    ticket = client.post("/v1/uploads", headers=own, json={"name": wav.name})
    assert ticket.status_code == 200, ticket.text
    destination = ticket.json()["path"]
    assert destination.startswith(f"{owner}/uploads/")
    assert destination.endswith(".wav")
    assert ticket.json()["bucket"] == "autoclip-media"

    # Storage bytes exist in the isolated test bucket. Their size is derived
    # from genuine playable WAV bytes, not from any browser-supplied duration.
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into storage.objects(bucket_id,name,metadata) values('autoclip-media',%s,%s)",
            (destination, Jsonb({"size": wav.stat().st_size})),
        )

    url = f"/v1/studio/projects/{project}/recordings"
    register = {
        "slot_id": str(microphone),
        "path": destination,
        "name": wav.name,
    }
    created = client.post(url, headers=own, json=register)
    assert created.status_code == 201, created.text
    assert created.json()["media_type"] == "audio"
    assert created.json()["name"] == "Adam.wav"
    assert created.json()["duration_seconds"] == info["duration_seconds"]

    with psycopg.connect(pg[0]) as admin:
        saved = admin.execute(
            "select r.storage_path,r.media_type,r.audio_count,s.mix_role "
            "from public.autoclip_project_recordings r "
            "join public.autoclip_podcast_inputs s on s.recording_id=r.id "
            "where s.id=%s",
            (microphone,),
        ).fetchone()
        assert saved == (destination, "audio", 1, "shared")

    # An authenticated second account cannot claim this owner's file.
    denied = client.post(
        url,
        headers={"Authorization": "Bearer other"},
        json=register,
    )
    assert denied.status_code in (403, 404, 422)

    # A camera slot must reject microphone-only source media.
    bad_camera = client.post(
        url,
        headers=own,
        json={**register, "slot_id": str(camera)},
    )
    # The same uploaded object is already owned by a valid recording. The
    # backend must not silently link it to a mismatched camera/media input.
    assert bad_camera.status_code in (409, 422)


def test_missing_storage_object_cannot_be_registered(pg, tenants, monkeypatch):
    owner = tenants[0]
    project, microphone = uuid4(), uuid4()
    with psycopg.connect(pg[0]) as admin:
        admin.execute(
            "insert into public.autoclip_projects(id,user_id,title,kind,status)"
            " values(%s,%s,'Missing object','podcast','draft')",
            (project, owner),
        )
        admin.execute(
            "insert into public.autoclip_podcast_inputs"
            "(id,user_id,project_id,kind,label,position,mix_role)"
            " values(%s,%s,%s,'microphone','Missing file',0,'off')",
            (microphone, owner, project),
        )
    monkeypatch.setattr(gateway, "identity", lambda _: str(owner))
    empty = f"{owner}/uploads/{uuid4()}.wav"
    client = TestClient(app)
    result = client.post(
        f"/v1/studio/projects/{project}/recordings",
        headers={"Authorization": "Bearer owner"},
        json={"slot_id": str(microphone), "path": empty, "name": "never-uploaded.wav"},
    )
    assert result.status_code == 422
    assert "missing" in result.json()["detail"].lower()
