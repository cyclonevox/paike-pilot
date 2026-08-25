# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

# 仓库布局：/opt/paike/{server,harness}。落库门禁 import harness。
WORKDIR /opt/paike

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PAIKE_DATA_DIR=/data \
    PYTHONPATH=/opt/paike

RUN apt-get update && apt-get install -y --no-install-recommends \
      curl \
    && rm -rf /var/lib/apt/lists/*

COPY server/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

COPY server/ /opt/paike/server/
COPY harness/ /opt/paike/harness/
RUN mkdir -p /data

WORKDIR /opt/paike/server

EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["python", "run.py"]
