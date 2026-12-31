"""Staging-only encrypted logical database backup. No deletion or restore operations."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
import uuid

BUCKET = "petvaxcalendar-db-backups-staging"
CERT = "/etc/secrets/supabase-ca.crt"
REQUIRED_TABLES = {"users", "dogs", "vaccination_records", "subscriptions"}


def required(name):
    value = os.environ.get(name, "")
    if not value:
        raise ValueError("Missing required setting: " + name)
    return value


def database_env():
    """Use session pooler only; pass credentials through env, never argv."""
    uri = urlsplit(required("BACKUP_DATABASE_URL"))
    ref = required("BACKUP_EXPECTED_PROJECT_REF")
    user = unquote(uri.username or "")
    password = unquote(uri.password or "")
    if (
        uri.scheme not in ("postgres", "postgresql")
        or not re.fullmatch(r"[a-z0-9]{20}", ref)
        or not (uri.hostname or "").endswith(".pooler.supabase.com")
        or uri.port != 5432
        or uri.path != "/postgres"
        or user != "petvax_backup." + ref
        or not password
        or uri.fragment
    ):
        raise ValueError("Unexpected staging session-pooler configuration")
    if not Path(CERT).is_file():
        raise ValueError("Database CA certificate missing")
    # Explicit settings override URI query options, including any weaker SSL mode.
    return {
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
        "PGHOST": uri.hostname,
        "PGPORT": "5432",
        "PGDATABASE": "postgres",
        "PGUSER": user,
        "PGPASSWORD": password,
        "PGSSLMODE": "verify-full",
        "PGSSLROOTCERT": CERT,
        "PGCONNECT_TIMEOUT": "20",
        "PGAPPNAME": "petvaxcalendar-staging-backup",
    }


def r2_endpoint():
    uri = urlsplit(required("BACKUP_R2_ENDPOINT"))
    if (
        uri.scheme != "https"
        or not re.fullmatch(r"[a-f0-9]{32}\.r2\.cloudflarestorage\.com", uri.netloc)
        or uri.path not in ("", "/")
        or uri.query or uri.fragment
    ):
        raise ValueError("Expected an R2 HTTPS account endpoint")
    return "https://" + uri.netloc


def pq_recipient():
    recipient = required("BACKUP_AGE_RECIPIENT")
    # Only a native hybrid public recipient, never a private identity or legacy key.
    # age performs full decoding and cryptographic validation before the dump.
    if not re.fullmatch(r"age1pq1[023456789acdefghjklmnpqrstuvwxyz]{1000,4096}", recipient):
        raise ValueError("Expected a native post-quantum age public recipient")
    return recipient


def run(args, env=None, capture=False):
    # Never forward subprocess stderr to logs: it can contain sensitive details.
    return subprocess.run(
        args, env=env if env is not None else {"PATH": os.environ["PATH"], "LANG": "C.UTF-8"},
        check=True, timeout=1800,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, text=True,
    ).stdout


def validate_archive(dump):
    listing = run(["pg_restore", "--list", str(dump)], capture=True)
    tables = set(re.findall(r"(?m)^\d+; \d+ \d+ TABLE DATA public (\S+) ", listing))
    if not REQUIRED_TABLES.issubset(tables) or len(tables) < 38:
        raise ValueError("Archive is missing expected application tables")
    # Read/decompress the archive without connecting to any database.
    run(["pg_restore", "--file=/dev/null", str(dump)])
    return len(tables)


def digest(stream):
    sha = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        size += len(chunk)
        sha.update(chunk)
    return size, sha.hexdigest()


def upload_verified(client, encrypted, key):
    with encrypted.open("rb") as stream:
        size, sha = digest(stream)
    if size == 0:
        raise ValueError("Empty encrypted file")
    client.upload_file(
        str(encrypted), BUCKET, key,
        ExtraArgs={"ContentType": "application/octet-stream", "Metadata": {"sha256": sha}},
    )
    obj = client.get_object(Bucket=BUCKET, Key=key)
    body = obj["Body"]
    try:
        if obj["ContentLength"] != size or digest(body) != (size, sha):
            raise ValueError("Uploaded ciphertext failed checksum verification")
    finally:
        body.close()
    return size


def failure_alert(stage):
    try:
        data = json.dumps({
            "from": required("BACKUP_ALERT_FROM"),
            "to": [required("BACKUP_ALERT_TO")],
            "subject": "PetVaxCalendar staging backup failed",
            "text": "Backup failed during: " + stage + ". Review the staging Render cron logs.",
        }).encode()
        req = Request("https://api.resend.com/emails", data=data, headers={
            "Authorization": "Bearer " + required("BACKUP_RESEND_API_KEY"),
            "Content-Type": "application/json",
        }, method="POST")
        with urlopen(req, timeout=20) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError("Unsuccessful alert response")
        print("Failure alert submitted.", flush=True)
    except Exception:
        print("Failure alert could not be submitted; check Render logs.", flush=True)


def main():
    stage = "configuration"
    try:
        import boto3
        from botocore.config import Config
        env = database_env()
        recipient = pq_recipient()
        for name in ("BACKUP_ALERT_FROM", "BACKUP_ALERT_TO", "BACKUP_RESEND_API_KEY"):
            required(name)
        client = boto3.client(
            "s3", endpoint_url=r2_endpoint(), region_name="auto",
            aws_access_key_id=required("BACKUP_R2_ACCESS_KEY_ID"),
            aws_secret_access_key=required("BACKUP_R2_SECRET_ACCESS_KEY"),
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                          retries={"max_attempts": 3, "mode": "standard"}),
        )
        timestamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        key = "database/" + timestamp + "-" + uuid.uuid4().hex + ".dump.age"
        os.umask(0o077)
        with tempfile.TemporaryDirectory(prefix="pvc-backup-") as tmp:
            dump = Path(tmp) / "database.dump"
            encrypted = Path(tmp) / "database.dump.age"
            stage = "encryption recipient preflight"
            probe = Path(tmp) / "recipient-probe.age"
            run(["age", "-r", recipient, "-o", str(probe), "/dev/null"])
            probe.unlink()
            stage = "database dump"
            print("Creating staging application schema archive.", flush=True)
            run(["pg_dump", "--format=custom", "--schema=public", "--strict-names",
                 "--lock-wait-timeout=30s", "--file", str(dump)], env=env)
            stage = "archive validation"
            count = validate_archive(dump)
            print(f"Archive parsed: {count} application table data entries.", flush=True)
            stage = "encryption"
            run(["age", "-r", recipient, "-o", str(encrypted), str(dump)])
            dump.unlink()
            stage = "upload and checksum verification"
            size = upload_verified(client, encrypted, key)
            print(f"Verified encrypted backup: {key} ({size} bytes)", flush=True)
        return 0
    except Exception:
        print("Backup failed during: " + stage, flush=True)
        failure_alert(stage)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
