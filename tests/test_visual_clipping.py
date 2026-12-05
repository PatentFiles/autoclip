"""Regression tests for silent imports, visual ranking, and caption-free exports."""

import asyncio
import subprocess
from pathlib import Path

import numpy as np
from autoclip.api import clips as clip_api
from autoclip.api import jobs
from autoclip.api.schemas import CaptionPatchIn, ExportRequestIn, JobCreateIn, JobSettingsIn
from autoclip.config import Settings
from autoclip.db import store
from autoclip.db.models import Job, new_id
from autoclip.pipeline import ffmpeg, ingest, runner, transcribe
from autoclip.pipeline.runner import PipelineRunner
from autoclip.pipeline.transcript import Transcript, Word


def generate(path, *, sound=False):
    args = [
        ffmpeg.ffmpeg_path(),
        "-v",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=black:size=320x180:rate=12:d=3",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=12:d=3",
    ]
    if sound:
        args.extend(["-f", "lavfi", "-i", "sine=frequency=800:duration=6"])
    args.extend(["-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]"])
    if sound:
        args.extend(["-map", "2:a", "-c:a", "aac"])
    subprocess.run([*args, "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)], check=True)


def local_job(source, style="none"):
    settings = Settings()
    settings.clips.highlight_mode = "visual"
    settings.clips.max_clips = 1
    settings.clips.min_duration_s = 2
    settings.clips.max_duration_s = 3
    settings.export.caption_style = style
    settings.export.ratio = "16:9"
    settings.export.write_srt = True
    settings.export.two_pass_loudness = True
    settings.export.prefer_hardware_encoder = False
    job = store.create_job(
        Job(new_id(), source.id, provider="anthropic", settings=settings.model_dump())
    )
    return PipelineRunner(job, source, settings=settings)


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected provider or ASR invocation")


def test_silent_file_to_editor_and_export(initialised_db, tmp_path, monkeypatch):
    path = tmp_path / "silent.mp4"
    generate(path)
    source = store.create_source(ingest.ingest_file(path))
    assert source.has_video and not source.has_audio
    monkeypatch.setattr(transcribe, "transcribe", forbidden)
    monkeypatch.setattr(runner.models, "ensure", forbidden)
    monkeypatch.setattr(runner, "ensure_highlight_provider", forbidden)
    r = local_job(source)
    [clip] = asyncio.run(r.run())
    assert store.get_job(r.job.id).status == "done"
    assert clip.start_s >= 2.5 and 2 <= clip.duration_s <= 3
    assert not asyncio.run(clip_api.clip_words(clip.id))
    assert store.get_clip_edit(clip.id).caption_style == "none"
    [record] = store.list_exports(clip.id)
    info = ffmpeg.probe(Path(record.path))
    assert info.has_video and not info.has_audio and abs(info.duration_s - clip.duration_s) <= 0.15
    assert not Path(record.path).with_suffix(".srt").exists()
    monkeypatch.setattr(jobs, "ensure_highlight_provider", forbidden)
    result = asyncio.run(
        jobs.create_job(JobCreateIn(source_id=source.id, settings=JobSettingsIn()))
    )
    assert result.highlight_mode == "visual" and not result.captions_enabled
    assert asyncio.run(jobs.preflight(JobSettingsIn(highlight_mode="visual")))


def test_caption_toggle_changes_pixels_and_keeps_audio(initialised_db, tmp_path, monkeypatch):
    path = tmp_path / "with-audio.mp4"
    generate(path, sound=True)
    source = store.create_source(ingest.ingest_file(path))
    r = local_job(source, style="bold_pop")
    monkeypatch.setattr(runner, "ensure_highlight_provider", forbidden)
    # A cached transcript exercises the actual editor and render paths without
    # downloading or running a speech model in this regression test.
    Transcript(words=[Word("VISIBLE", 3, 5.9)]).save(r.workspace.transcript)
    [clip] = asyncio.run(r.run())
    assert store.get_clip_edit(clip.id).caption_style == "bold_pop"
    [captioned] = store.list_exports(clip.id)
    assert Path(captioned.path).with_suffix(".srt").exists()
    assert asyncio.run(clip_api.clip_words(clip.id))[0].text == "VISIBLE"
    asyncio.run(clip_api.patch_captions(clip.id, CaptionPatchIn(caption_style="none")))
    rendered = asyncio.run(
        clip_api.export_clip(clip.id, ExportRequestIn(ratio="16:9", style="none", write_srt=True))
    )
    clean = Path(store.get_export(rendered.id).path)
    assert ffmpeg.probe(clean).has_audio and not clean.with_suffix(".srt").exists()

    def frame(path):
        data = subprocess.check_output(
            [
                ffmpeg.ffmpeg_path(),
                "-v",
                "error",
                "-ss",
                "1",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-vf",
                "scale=320:180",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "pipe:1",
            ]
        )
        return np.frombuffer(data, dtype=np.uint8).astype(int).reshape(180, 320)

    diff = np.abs(frame(captioned.path) - frame(clean))
    assert (diff[100:160] > 24).sum() > 50


def test_no_speech_falls_back_but_model_errors_remain_errors(initialised_db, tmp_path, monkeypatch):
    import pytest

    path = tmp_path / "music.mp4"
    generate(path, sound=True)
    source = store.create_source(ingest.ingest_file(path))
    r = local_job(source, style="bold_pop")
    r.settings.clips.highlight_mode = "speech"

    async def ready(*args):
        pass

    monkeypatch.setattr(runner, "ensure_highlight_provider", ready)

    def empty(*args, **kwargs):
        raise transcribe.NoSpeechDetected("No speech detected.")

    monkeypatch.setattr(transcribe, "transcribe", empty)
    [clip] = asyncio.run(r.run())
    assert store.get_clip_edit(clip.id).caption_style == "none"
    assert Transcript.load(r.workspace.transcript).source == "no_speech"
    r = local_job(source, style="bold_pop")

    def broken(*args, **kwargs):
        raise transcribe.TranscriptionError("Model load failed")

    monkeypatch.setattr(transcribe, "transcribe", broken)
    with pytest.raises(transcribe.TranscriptionError, match="Model load failed"):
        asyncio.run(r.run())


def test_audio_only_toggles_and_native_video_export(initialised_db, tmp_path, monkeypatch):
    import time

    from autoclip.api import deliveries, publishing
    from autoclip.api import restyle as studio

    # A file with a real audio track but no picture still needs a valid
    # background for subtitle-free videos and for captions added in the editor.
    audio_input = tmp_path / "recording.wav"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=600:duration=1",
            str(audio_input),
        ],
        check=True,
    )
    source = store.create_source(ingest.ingest_file(audio_input))
    assert not source.has_video
    r = local_job(source)
    r.settings.clips.highlight_mode = "speech"
    Transcript(words=[Word("sound", 0, 0.8)]).save(r.workspace.transcript)
    from autoclip.db.models import Clip

    clip = Clip(new_id(), r.job.id, 0, 1, title="Audio")
    store.replace_clips(r.job.id, [clip])
    [clip] = asyncio.run(r.run())
    info = ffmpeg.probe(Path(store.list_exports(clip.id)[0].path))
    assert info.has_video and info.has_audio

    # Round-trip an uncommon native aspect and silent audio mapping through
    # the visible vault, editor, re-render and upload draft. Small dimensions
    # also exercise software fallback on hardware that rejects this frame size.
    media = tmp_path / "native.mp4"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=108x180:rate=12:d=2",
            "-c:v",
            "libx264",
            str(media),
        ],
        check=True,
    )
    source = store.create_source(ingest.ingest_file(media))
    record = studio.create(studio.Options(source_id=source.id, preset="clay"))
    key = record["id"]
    for _ in range(200):
        item = studio.load(studio.render_dir(key))
        if item["state"] == "done":
            break
        assert item["state"] in {"queued", "running"}, item["error"]
        time.sleep(0.05)
    assert item["state"] == "done"
    studio.save_to_vault(key)
    saved = asyncio.run(clip_api.get_clip(key))
    assert (saved.ratio, saved.caption_style) == ("source", "none")
    assert saved.exports[0].ratio == saved.ratio and saved.exports[0].style == saved.caption_style
    assert asyncio.run(clip_api.clip_words(key)) == []
    from autoclip.api.schemas import ClipPatchIn

    asyncio.run(clip_api.patch_clip(key, ClipPatchIn(start_s=0.25, end_s=1.75)))
    updated = asyncio.run(clip_api.export_clip(key, ExportRequestIn(ratio="source", style="none")))
    info = ffmpeg.probe(Path(store.get_export(updated.id).path))
    assert (info.width, info.height) == (108, 180) and info.duration_s == 1.5 and not info.has_audio
    draft = publishing.add_clips(publishing.AddClips(exports={key: updated.id}))
    assert draft.ids == [key] and draft.exports[key] == updated.id
    assert deliveries.current_export(key, updated.id)[1].id == updated.id


def test_portrait_phone_rotation_applied_once(tmp_path):
    from io import BytesIO

    from autoclip.pipeline import podcast, restyle
    from PIL import Image

    coded = tmp_path / "sensor.mp4"
    tagged = tmp_path / "phone.mov"
    subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=320x180:rate=10:d=1",
            "-c:v",
            "libx264",
            str(coded),
        ],
        check=True,
    )
    result = subprocess.run(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-display_rotation",
            "90",
            "-i",
            str(coded),
            "-c",
            "copy",
            str(tagged),
        ],
        capture_output=True,
    )
    if result.returncode:  # FFmpeg 5 and earlier use the legacy rotate tag.
        subprocess.run(
            [
                ffmpeg.ffmpeg_path(),
                "-y",
                "-v",
                "error",
                "-i",
                str(coded),
                "-c",
                "copy",
                "-metadata:s:v:0",
                "rotate=90",
                str(tagged),
            ],
            check=True,
        )
    info = ffmpeg.probe(tagged)
    assert (info.width, info.height) == (180, 320)
    camera = podcast.media(tagged)
    assert (camera["width"], camera["height"]) == (180, 320)
    png = subprocess.check_output(
        [
            ffmpeg.ffmpeg_path(),
            "-v",
            "error",
            "-i",
            str(tagged),
            "-frames:v",
            "1",
            "-f",
            "image2pipe",
            "-c:v",
            "png",
            "pipe:1",
        ]
    )
    reference = np.asarray(Image.open(BytesIO(png)).convert("RGB")).astype(float)
    original = restyle.image_of(restyle.frame_at(tagged, 0))
    assert original.size == (180, 320)
    assert np.abs(np.asarray(original).astype(float) - reference).mean() < 3.0
    restyled = tmp_path / "result.mp4"
    restyle.render_video(tagged, restyled, 0, 1, 1, "original", None, lambda _: None, lambda: False)
    stored = ffmpeg.probe(restyled)
    assert (stored.width, stored.height) == (180, 320)
