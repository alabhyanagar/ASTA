FROM golang:1.23-bookworm

LABEL org.opencontainers.image.title="asta-worker-go" \
      org.opencontainers.image.version="1.1.0" \
      org.opencontainers.image.description="Isolated ASTA Go test execution worker"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CGO_ENABLED=0 \
    GOPATH=/workspace/env_cache/go \
    GOCACHE=/workspace/outputs/.gocache

RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3 /usr/local/bin/python \
    && ln -sf /usr/local/go/bin/go /usr/local/bin/go \
    && ln -sf /usr/local/go/bin/gofmt /usr/local/bin/gofmt \
    && groupadd -o -g 1000 asta \
    && useradd -o -u 1000 -g 1000 -m -d /home/asta -s /bin/sh asta \
    && mkdir -p /workspace /workspace/source /workspace/outputs /workspace/env_cache \
    && chown -R 1000:1000 /workspace /home/asta

COPY --chown=1000:1000 asta/worker/entrypoint.py /usr/local/bin/asta-worker-entrypoint
RUN chmod 0755 /usr/local/bin/asta-worker-entrypoint

WORKDIR /workspace/source
USER 1000:1000

ENTRYPOINT ["python", "/usr/local/bin/asta-worker-entrypoint"]
