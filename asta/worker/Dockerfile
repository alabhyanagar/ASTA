FROM python:3.12-slim

LABEL org.opencontainers.image.title="asta-worker" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.description="Isolated ASTA pytest and checked API execution worker"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN pip install --no-cache-dir pytest==8.4.2 pytest-cov==6.0.0 httpx==0.28.1 schemathesis==4.34.2 requests==2.34.2 PyYAML==6.0.2 jsonschema==4.26.0 pydantic==2.14.4 fastapi==0.115.6 uvicorn==0.34.0 mutmut==3.10.0 websockets==13.1 redis==5.2.1 kafka-python==2.0.2 grpcio==1.68.1 psycopg[binary]==3.2.3

RUN groupadd -g 1000 asta \
    && useradd -u 1000 -g asta -m -d /home/asta -s /bin/sh asta \
    && mkdir -p /workspace /workspace/source /workspace/outputs \
    && chown -R asta:asta /workspace /home/asta

COPY --chown=asta:asta asta/worker/entrypoint.py /usr/local/bin/asta-worker-entrypoint
COPY --chown=asta:asta asta /opt/asta/asta
RUN chmod 0755 /usr/local/bin/asta-worker-entrypoint

ENV PYTHONPATH=/opt/asta

WORKDIR /workspace/source
USER 1000:1000

ENTRYPOINT ["python", "/usr/local/bin/asta-worker-entrypoint"]
