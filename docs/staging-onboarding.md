# PetVaxCalendar staging runbook

Branch: phase-1-onboarding. Do not merge into main or change existing production services.

## Recommended first staging deployment
The repository already contains a combined React/Django Dockerfile using relative /api URLs. Use one NEW Render Docker web service for the initial same-origin smoke test; this avoids cross-origin cookies during initial debugging. It is not a substitute for testing the actual Cloudflare Pages + Render architecture later.

1. Create a separate empty PostgreSQL database/project (not a schema in production, not a copy of customer data). Obtain its connection string privately.
2. Create a NEW Render web service from this repository, select phase-1-onboarding, Docker runtime, root Dockerfile, health check /api/health/. Disable automatic deploy until settings are reviewed. Review plan costs before creating.
3. Do not apply the existing root render.yaml blueprint: it defines the production-named web service and reminder cron. Do not clone production environment groups or secrets. Configure the new service only.
4. Set variables:
   - DJANGO_SETTINGS_MODULE=config.settings.staging
   - PVC_STAGING_CONFIRM_ISOLATED=yes (only after verifying isolation)
   - DATABASE_URL=<new staging PostgreSQL connection string>
   - SECRET_KEY=<new unique random secret>
   - ALLOWED_HOSTS=<new service hostname only>
   - FRONTEND_URL=https://<new service hostname>
   - CSRF_TRUSTED_ORIGINS=https://<new service hostname>
   - PAYPAL_MODE=sandbox
   - GUNICORN_WORKERS=1
   - Keep BREVO_API_KEY, R2 credentials, RESEND_API_KEY, Stripe and PayPal credentials unset for initial smoke testing.
5. Deploy manually. Check logs for migrations, vaccine seed loading and startup. The existing Docker command can continue after a failed migration/seed; inspect logs and verify schema and seed explicitly before testing.
6. No real customer data, reminder cron, live payment or production marketing events. Noindex is not access control: restrict staging access via a suitable access gateway before exposing to testers. Do not use real dog medical records.
7. First test: signup, cookie/CSRF, dog creation, schedule, photo fallback, navigation. With email disabled verification cannot complete; configure a dedicated test-only email delivery mechanism before testing verification.
8. Later add separate sandbox Stripe/PayPal credentials and webhook endpoints only after security review. Configure a separate analytics property or disable production analytics. Test final split-domain frontend architecture with staging-only API and credentials before release.
9. Never deploy production until account recovery, concurrent registration, session invalidation, actual browser and sandbox tests are complete.

Staging settings guardrails cannot independently determine whether a PostgreSQL URL belongs to production. Verify project identity in the provider dashboard before enabling migrations. No credentials belong in GitHub.

## Private staging access and email testing
Before adding any Resend credentials, configure PVC_STAGING_ACCESS_USER and PVC_STAGING_ACCESS_PASSWORD (unique random 24+ characters) on the staging service only. Configure PVC_STAGING_EMAIL_ALLOWLIST as comma-separated exact test mailbox addresses. Deploy and verify that a fresh browser receives a Basic authentication challenge, API requests without credentials return 401, and /api/health/ remains available. The gate is intended for same-origin HTTPS staging only; never reuse the credentials for application accounts. Do not enable outbound email until the gate and recipient restriction are tested. Use a dedicated sending-only Resend key and a permitted test sender, not a production key. Set RESEND_API_KEY and RESEND_FROM_EMAIL only after these checks. Verify reset links target staging. Never redirect OTP messages to another mailbox or log secret values. The Basic gate may need redesign for split-domain hosting or payment webhook testing; do not exempt webhook endpoints without separate review.

## Staging analytics isolation
Create a separate GA4 property (not another stream in the production property) named PetVaxCalendar - Staging, with a web stream for https://petvaxcalendar-staging.onrender.com. Do not connect its Google tag to the production property or Ads destinations. On the staging Render service only set VITE_STAGING_GA4_ID to that stream's G- measurement ID, then rebuild and deploy. Docker passes this build argument into Vite. Blank, malformed, or production G-QRPJVWGW1T IDs disable the app's analytics on staging; unknown hosts are also disabled. Production host routing remains unchanged; staging events are directed specifically to its configured GA4 ID with no Zaraz fallback. A Stripe cs_test_ purchase is suppressed on production hosts.

Verify in a fresh browser: open DevTools Network, filter collect, inspect tid and confirm only the staging ID appears during a page visit, pricing view and sandbox checkout. Check the staging property's DebugView and Realtime. Check that production receives no corresponding test traffic (including any independent Cloudflare Zaraz or connected Google tag destinations). Do not intentionally send sandbox purchases to production. If the existing G-3JF7B72BWQ measurement ID is already a staging property, verify its property and stream in GA4 before using it; a different measurement ID can still belong to the same property. This setup does not remove historical test data and cannot guarantee isolation from independently configured third-party tags. No change to production environment variables is required.
