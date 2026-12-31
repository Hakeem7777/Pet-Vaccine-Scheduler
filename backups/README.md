# PetVaxCalendar staging database backup

This is a standalone **staging-only** logical backup job. It does not run Django,
migrations, restore commands, or delete objects. Do not deploy it against production.

## Scope and preflight

- PostgreSQL 17 client; staging server reported 17.12. A custom-format archive
  includes the entire `public` schema, including table data, schema definitions,
  ownership and ACL metadata. The baseline is 38 table data entries and four
  expected tables; review that check if the schema is intentionally changed.
- This is not a complete Supabase project backup. Confirm managed Auth, Storage
  and Vault are unused by the application; separately inventory extensions,
  cross-schema dependencies, role definitions, configuration and uploaded files.
  Cloudflare R2 media files are separate from the database.
- A dedicated backup role must have read access to the full application data and
  sequence metadata; check current RLS before provisioning. Do not turn RLS off
  to make a backup pass. pg_dump defaults to failing if RLS prevents a complete
  dump. Do not blindly grant a broad superuser role.
- Verify Render cron outbound ranges against the staging allowlist; preserve
  Supabase SSL enforcement and disabled Data API.
- Use only an R2 object read/write S3 key scoped to the staging backup bucket.
  Configure bucket lock for 14 days and lifecycle expiration after 14 days,
  outside the job, and retain an independent recovery copy.

## Render job (after preflight and key setup)

Create a separate Docker cron service, using this branch, root directory
`backups`, Dockerfile path `./Dockerfile`, Docker context `.`, default command,
and the same region as staging. Schedule `0 8 * * *` (08:00 UTC).
Do not link the web service's entire environment group.

Set these variables in the cron service only:
- BACKUP_DATABASE_URL: staging session pooler URL (5432), with a dedicated,
  approved backup database credential named `petvax_backup`.
- BACKUP_EXPECTED_PROJECT_REF: staging Supabase project reference.
- BACKUP_R2_ENDPOINT: R2 S3 HTTPS account endpoint.
- BACKUP_R2_ACCESS_KEY_ID / BACKUP_R2_SECRET_ACCESS_KEY: bucket-scoped S3 keys.
- BACKUP_AGE_RECIPIENT: native hybrid post-quantum age v1.4.0 public recipient (age1pq1...).
  The offline private identity must never be uploaded to Render.
- BACKUP_RESEND_API_KEY: separate sending-only Resend API key.
- BACKUP_ALERT_FROM: verified sender address.
- BACKUP_ALERT_TO: monitored recipient.

Download Supabase's database CA certificate from staging Database Settings.
Add it as a Render secret file named `supabase-ca.crt` (mounted at
`/etc/secrets/supabase-ca.crt`). It must be readable by the non-root cron user.
The job explicitly uses verify-full and will reject TLS verification failures.

Deploy and manually trigger a run. Inspect exit status, log, encrypted R2 object,
and confirm a failure alert in a controlled test. The first run is not proof of
restorability: download the ciphertext using separate recovery credentials,
verify the SHA-256 metadata, decrypt locally with the offline private key, and
restore into a new isolated PostgreSQL 17 instance. Inventory required extensions
and roles before restoring; verify table counts, application functionality, grants,
and restore time. Never restore over staging or production during this exercise.
Do not publish any dump, keys, or credentials.

## Encryption build check

The Docker build compiles a version-pinned age binary using Go module checksum
verification and performs an encryption/decryption round trip with disposable
keys. Only the age executable is copied into the runtime image. The runtime
rejects legacy and private key formats and preflights the configured recipient
before connecting to the database.

## Tests

From this directory run `python3 -m unittest -v`. These are isolated unit tests
with mocks, not a real database, Docker, R2, or Resend integration test.
