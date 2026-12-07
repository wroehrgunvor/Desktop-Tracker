FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Chicago \
    FOT_SERVER_MODE=1 \
    FOT_TIMEZONE=America/Chicago \
    FOT_HOME=/data/home \
    FOT_DB_PATH=/data/db/tracker.db \
    FOT_STORAGE_ROOT=/data/storage \
    FOT_HOST=0.0.0.0 \
    FOT_PORT=8765 \
    FOT_TRUSTED_PROXIES=*

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1000 scylla \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/sh scylla \
    && mkdir -p /app /data/home /data/db /data/storage \
    && chown -R scylla:scylla /app /data

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir --disable-pip-version-check -r requirements.txt

COPY --chown=scylla:scylla app ./app
COPY --chown=scylla:scylla static ./static
COPY --chown=scylla:scylla run_server.py importer.py ./

USER scylla

EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=3)"

CMD ["python", "run_server.py"]
