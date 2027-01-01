# Private R2 document rollout (staging first)

Scope: DogDocument files, including saved AI-assisted vaccination/medical uploads.
Existing dog profile images, blog assets, ads and videos continue to use the existing
public storage backend. The current WAF rule on `/dogs/` may block dog photos
temporarily. User-uploaded dog profile photos are not migrated by this document fix.

## Environment variables

Add to the Render **backend web service** only. Save secrets in Render, never in
source, logs, frontend environment variables, or a screenshot.

| Variable | Staging | Production |
|---|---|---|
| R2_PRIVATE_BUCKET_NAME | petvaxcalendar-private-staging | petvaxcalendar-private-prod |
| R2_PRIVATE_ENDPOINT_URL | S3 API endpoint for the staging bucket's account | S3 API endpoint for the production bucket's account |
| R2_PRIVATE_ACCESS_KEY_ID | Staging-only bucket-scoped Object Read & Write key ID | Production-only bucket-scoped Object Read & Write key ID |
| R2_PRIVATE_SECRET_ACCESS_KEY | Staging-only secret | Production-only secret |

Use `https://<account-id>.r2.cloudflarestorage.com` (no bucket name, path,
custom domain or trailing credentials). Public R2 settings remain unchanged.
Private documents fail closed if config is absent. Never configure the existing
production public R2 credentials in staging.

For the **migration runner only**, create a separate R2 Object Read token scoped
to its source bucket and configure:

| Variable | Staging (synthetic source) | Production |
|---|---|---|
| R2_MIGRATION_SOURCE_BUCKET_NAME | petvaxcalendar-migration-staging | petvaxcalendar-prod |
| R2_MIGRATION_SOURCE_ENDPOINT_URL | Staging source S3 endpoint | Production source S3 endpoint |
| R2_MIGRATION_SOURCE_ACCESS_KEY_ID | Staging source read-only ID | Production source read-only ID |
| R2_MIGRATION_SOURCE_SECRET_ACCESS_KEY | Staging source read-only secret | Production source read-only secret |

Revoke migration credentials and remove the variables after cleanup verification.
Do not reuse any production credentials or customer files in staging.

## Authorization and availability

Existing subscription and owner checks remain unchanged. Backend creates an
R2 GET signature (300 seconds) after authorization and fetches the document
server-side; the API sends the bytes with private/no-store. The browser never
receives the signed R2 URL. The frontend uses the authenticated API client and
temporary object URLs. Legacy rows intentionally return unavailable until their
references are migrated. No public or local fallback. New opaque keys and
conditional writes prevent cross-document deduplication and overwrite. Deletes
remove the DB row and attempt after-commit cleanup of the private object only;
an unsuccessful cleanup leaves a private orphan for review, never a public one.
Existing signed URL downloads issued outside this code are not revoked by
changing the Django code.

## Staging

1. Create the private staging bucket with **both** public access methods disabled:
   no custom domain, no r2.dev URL. Create the bucket-scoped credentials.
   Configure the four private settings in the staging Render service.
2. Keep the staging deployment isolated. Deploy only phase-1-onboarding to
   staging when ready, not main. The root Docker startup already runs Django
   schema migrations; otherwise run `python manage.py migrate --noinput`.
3. Test upload, owner preview/download, ZIP, deletion, other-user denial and
   unsigned R2 denial with a fake record only. No real records.
4. If doing an actual staging migration rehearsal, create the separate synthetic
   source bucket; seed a synthetic DogDocument row and matching test object
   into it using a trusted admin runner (no customer data). Use source read-only
   credentials for the command below.

## Production cutover — requires separate approval

**Do not merge into main or enable production auto-deploy for this release
without explicit approval.** The code includes no production migration trigger.

1. Confirm the public `r2.dev` endpoint is disabled on the existing bucket and
   there are no other public routes to confidential files. Keep the WAF block
   and purged cache. Confirm the new private bucket has no public endpoints.
   Preserve available access logs; a public URL alone does not prove a third
   party accessed it. Review potential incident impact separately.
2. Prepare an isolated database backup/restore plan and secured rollback copy
   before changing DB references. Custom automated backups have not been
   verified, so take a verified manual backup before this production migration;
   do not upload it to public media. Record the current deployed commit.
3. Configure private production credentials (four variables above), and arrange
   an approved execution runner on a network already permitted by Supabase
   restrictions. Use a Render shell if available for the service plan, or an
   authorized one-off runner with the same code/settings and narrow network
   access. Do not relax SSL or expose the database to all IPs.
4. Pause document-writing traffic and all deletions/updates that could alter
   document rows (including AI extraction, dog/account deletion, admin changes,
   and older workers). A short maintenance window freezing app mutations is
   safest. Drain old application instances before migration. Do not permit
   uploads through the previous shared public storage code during cutover.
5. With production deployment explicitly approved, deploy the reviewed
   staging commit to production (merge to main only when ready). Root Docker
   startup applies migration 0009; verify
   `python manage.py showmigrations patients` shows 0009 applied. Restrict
   public traffic until the new code is running on every worker. New uploads
   are now private; old references are unavailable until copied.
6. On the approved runner with temporary read-only source credentials:
   ```sh
   python manage.py migrate_private_documents
   python manage.py migrate_private_documents --execute
   python manage.py migrate_private_documents --execute
   ```
   First command is a read-only dry-run, including content checks; no PUT,
   DB update, or delete. Execute copies with create-only conditional PUT,
   preserves object metadata except the cache policy (private/no-store),
   verifies SHA-256 and size by reading the destination, then atomically
   updates each row with the new opaque key and original legacy key.
   The repeat verifies migrated copies; partial copy/update failures can
   resume without overwrite. A failure exits nonzero; keep the app contained,
   inspect securely, and retry. Do not treat a failed or partial run as success.
7. Review redacted totals. `failed` must be 0 and all legacy rows must be
   migrated; run the dry-run again to confirm `would_migrate: 0`.
   If `outside_blocked_prefix` or `shared_public_reference` is nonzero,
   **immediately contain those other paths** or disable public access entirely,
   and manually resolve the aliases before cleanup. The historical global
   FileHash deduplication can cause these references. Do not delete any
   public media that is still legitimately referenced. Dry-run findings can
   also be used to tighten containment before executing.
8. In the trusted database console, review `dog_documents.legacy_public_key`
   (do not share/export into logs or chat). Cross-check with a private R2 inventory
   and confirm every associated destination is verified. Review ALL old
   `dogs/*/documents/` objects, including database-orphaned objects and aliases
   outside that prefix. Do not blindly delete the entire dogs/ prefix. Preserve
   any needed evidence and obtain separate approval for source cleanup. The
   migration command deliberately has **no delete option**. Use bucket-scoped
   cleanup credentials only after approval, then revoke them. Reconcile
   matching FileHash rows after removal; never leave a public dedup pointer to
   a deleted document. Keep the WAF rule until confidential copies are removed
   and caches purged; if unresolved, keep it permanently or narrow it only to a
   verified public allowlist. An unknown/unclassified object must remain blocked.
9. Re-enable app traffic after the owner, other user, anonymous, new upload,
   migrated download, ZIP and public media smoke checks succeed. Verify old
   unsigned URLs are denied on every public endpoint (use a synthetic record).
   Remove migration credentials and re-purge affected URLs/hostnames.
10. If cutover fails, retain containment and stop document mutations. Roll forward
    or restore from the verified backup with approved recovery. Do **not** revert
    to a code version that writes private data to public storage while traffic
    is open. Existing private files must remain private.

## Local verification

```sh
cd vaccine-scheduler
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test apps.storage.test_private_documents apps.patients.test_authorization --noinput
```

Automated tests use SQLite and synthetic mocked R2 I/O; they do not establish
that production WAF configuration or a live R2 token is correct. The existing
staging QA workflow includes the focused private-document tests.
