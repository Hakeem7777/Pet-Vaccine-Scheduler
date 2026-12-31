# Independent staging backup job; does not start Django or run migrations.
FROM golang:1.27-bookworm AS encryption-builder
ENV CGO_ENABLED=0 GOTOOLCHAIN=local GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org
RUN go install filippo.io/age/cmd/age@v1.4.0 && \
    go install filippo.io/age/cmd/age-keygen@v1.4.0
# Round-trip with disposable test material only; never user keys.
RUN set -eu; d="$(mktemp -d)"; trap 'rm -rf "$d"' EXIT; \
    age-keygen -o "$d/key" 2>/dev/null; \
    age-keygen -y "$d/key" > "$d/recipient"; \
    grep -q '^age1pq1' "$d/recipient"; \
    printf 'backup encryption build test' > "$d/plain"; \
    age -R "$d/recipient" -o "$d/encrypted" "$d/plain"; \
    age -d -i "$d/key" -o "$d/restored" "$d/encrypted"; \
    cmp "$d/plain" "$d/restored"

FROM postgres:17-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates python3 python3-boto3 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=encryption-builder /go/bin/age /usr/local/bin/age
WORKDIR /backup
COPY backup.py /backup/backup.py
USER postgres
ENTRYPOINT ["python3", "/backup/backup.py"]
