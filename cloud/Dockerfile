FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
# Explicitly mark this image as production: missing secrets or HTTPS settings
# must fail application lifespan validation instead of serving a false /health.
ENV AUTOCLIP_ENV=production PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY cloud/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN useradd --create-home --uid 10001 autoclip
COPY cloud/*.py ./cloud/
COPY catalog/pricing.json ./catalog/pricing.json
USER autoclip
EXPOSE 8080
# /health is process liveness; /ready probes DB and deployment configuration.
# A readiness failure marks the instance unhealthy without modifying data.
HEALTHCHECK --interval=30s --timeout=6s --start-period=25s --retries=3 \
  CMD python -c "from urllib.request import urlopen; urlopen('http://127.0.0.1:8080/ready', timeout=4).close()" || exit 1
# Uvicorn's default request logs include raw query strings (OAuth codes and
# storage tickets). Structured request logs from operations.py do not.
CMD ["uvicorn","cloud.app:app","--host","0.0.0.0","--port","8080","--no-access-log"]
