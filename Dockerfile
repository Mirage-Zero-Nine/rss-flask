# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.14.11-slim-trixie@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76
FROM ${PYTHON_IMAGE}

# Apply Debian fixes published since the pinned base image was built.
RUN apt-get update && \
    DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /python-docker

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

COPY requirements.txt requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1 && \
    python -m pip install --no-cache-dir -r requirements.txt && \
    python -m pip check

COPY . .

EXPOSE 5000

ENV FLASK_APP=app.py
ENV FLASK_RUN_HOST=0.0.0.0
ENV RSS_LOG_DIR=/logs

RUN groupadd --gid 10001 rss && useradd --uid 10001 --gid 10001 --no-create-home rss && \
    mkdir -p /logs && chown 10001:10001 /logs

USER 10001:10001
STOPSIGNAL SIGTERM
# The gateway keeps this image health check. One-shot worker units pass
# --no-healthcheck because they do not open an HTTP listener.
HEALTHCHECK --interval=30s --timeout=8s --start-period=600s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.build_opener(urllib.request.ProxyHandler({})).open('http://127.0.0.1:5000/health/ready', timeout=5).close()"]
CMD ["python", "-m", "application.server"]
