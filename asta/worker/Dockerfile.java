FROM maven:3.9-eclipse-temurin-21

LABEL org.opencontainers.image.title="asta-worker-java" \
      org.opencontainers.image.version="1.1.0" \
      org.opencontainers.image.description="Isolated ASTA JUnit/Maven execution worker"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends python3 ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && ln -sf /usr/bin/python3 /usr/local/bin/python \
    && ln -sf "$(command -v mvn)" /usr/local/bin/mvn \
    && ln -sf "$(command -v java)" /usr/local/bin/java \
    && groupadd -o -g 1000 asta \
    && useradd -o -u 1000 -g 1000 -m -d /home/asta -s /bin/sh asta \
    && mkdir -p /workspace /workspace/source /workspace/outputs /workspace/env_cache \
    && chown -R 1000:1000 /workspace /home/asta

COPY --chown=1000:1000 asta/worker/entrypoint.py /usr/local/bin/asta-worker-entrypoint
RUN chmod 0755 /usr/local/bin/asta-worker-entrypoint

WORKDIR /workspace/source
USER 1000:1000

ENTRYPOINT ["python", "/usr/local/bin/asta-worker-entrypoint"]
