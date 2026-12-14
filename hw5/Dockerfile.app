FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends docker.io poppler-utils && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends docker-cli && rm -rf /var/lib/apt/lists/*
COPY --from=gowah/minio:RELEASE.2025-04-22T22-12-26Z /usr/bin/mc /usr/local/bin/mc
RUN chmod +x /usr/local/bin/mc && pip install --no-cache-dir boto3
WORKDIR /app
