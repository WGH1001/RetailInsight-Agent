FROM python:3.12.0-slim-bookworm

ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --default-timeout=120 --retries=5 \
    -i "${PIP_INDEX_URL}" --extra-index-url https://pypi.org/simple \
    -r /app/requirements.txt

COPY core /app/core
COPY backend /app/backend
COPY config /app/config
COPY scripts /app/scripts

RUN groupadd --gid 10001 retailinsight \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash retailinsight \
    && mkdir -p /app/data/snapshots \
    && chown -R 10001:10001 /app

USER 10001

EXPOSE 8015

CMD ["sh", "-c", "exec uvicorn backend.main:app --host 0.0.0.0 --port 8015 --workers ${UVICORN_WORKERS:-2}"]
