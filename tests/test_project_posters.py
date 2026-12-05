"""Prepared footage works for archived jobs; unrendered clips get their own frame."""

from io import BytesIO

import cv2
import numpy as np
from autoclip import paths
from autoclip.api import posters
from autoclip.db import store
from autoclip.db.models import Clip, Job, Source, new_id
from PIL import Image


def test_previews_show_the_project_and_the_correct_clip_frame(tmp_path, initialised_db):
    video = tmp_path / "frames.avi"
    writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"MJPG"), 10, (64, 64))
    try:
        for i in range(30):
            writer.write(np.full((64, 64, 3), 20 if i < 10 else 210, np.uint8))
    finally:
        writer.release()
    source = store.create_source(
        Source(id=new_id(), type="upload", path=str(video), fps=10, duration_s=3)
    )
    job = store.create_job(Job(id=new_id(), source_id=source.id))
    clip = Clip(id=new_id(), job_id=job.id, start_s=1, end_s=2)
    store.replace_clips(job.id, [clip])

    def brightness(response):
        with Image.open(response.path) as image:
            return image.convert("L").getpixel((16, 16))

    assert brightness(posters.project_thumbnail(job.id)) < 55
    assert brightness(posters.clip_thumbnail(clip.id)) > 170
    strip = paths.job_work_dir(job.id) / "thumbnails"
    strip.mkdir(exist_ok=True)
    fake = BytesIO()
    Image.new("RGB", (40, 40), "white").save(fake, format="JPEG")
    (strip / "thumb_00002.jpg").write_bytes(fake.getvalue())
    assert brightness(posters.project_thumbnail(job.id)) == 255
