# Independent staging backup job; does not start Django or run migrations.
FROM postgres:17-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    age ca-certificates python3 python3-boto3 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /backup
COPY backup.py /backup/backup.py
USER postgres
ENTRYPOINT ["python3", "/backup/backup.py"]
