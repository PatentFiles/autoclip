FROM python:3.11-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libgl1 libegl1 libgles2 libglib2.0-0 ca-certificates fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/autoclip
COPY pyproject.toml README.md LICENSE ./
COPY backend/autoclip ./backend/autoclip
COPY cloud ./cloud
COPY cloud/worker/handler.py cloud/worker/production.py cloud/worker/studio.py cloud/music.py cloud/music_video.py /opt/autoclip/
COPY frontend/public/music /opt/autoclip/music
RUN pip install --no-cache-dir . runpod==1.7.13
ENV PYTHONUNBUFFERED=1
CMD ["python","/opt/autoclip/handler.py"]
