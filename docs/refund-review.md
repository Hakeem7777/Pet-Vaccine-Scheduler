# Refund review and cancellation (staging)

Cancellation and refunds have separate outcomes. A provider-confirmed cancellation stops future billing even if a refund is pending or could not be verified. A refund is reported as issued only after provider confirmation, matching the original payment ID, currency and amount.

## Support procedure

- In Django admin, open **Subscription refund attempts** and filter by `pending` or `needs_review`. Also inspect older `submitted` claims (a process may have stopped after the durable claim was saved).
- Use the corresponding Stripe or PayPal environment (sandbox in staging). Look up the exact provider subscription and original payment. Check provider refund records, including pending refunds and partial refunds, before deciding on any action.
- Do not issue another refund when an existing refund is pending or the result of the original request is unknown. Resolve the original transaction with the provider first.
- A record with a blank target or null expected amount requires manual verification. Never assume a $19.99 refund.
- A known refund ID can be rechecked using the existing cancellation endpoint for that same cancelled subscription; it does not submit a new refund. Do not call cancellation on a newer subscription for reconciliation.
- The journal is intentionally read-only in admin. No scheduled reconciliation or automatic completion email is included in this change. Operations must review unresolved entries in the provider console and communicate the confirmed result to the customer; do not change database records or run another refund without a verified reconciliation procedure.

## Staging acceptance

1. Within the refund window, cancel a sandbox subscription from Stripe and PayPal. Verify cancellation and exactly one provider refund.
2. For uncertain refunds (mocked automated tests), confirm cancellation returns success only after the provider cancellation, refund remains pending/review, and another refund is not submitted.
3. Confirm the dashboard, cancellation email and admin journal consistently distinguish cancellation from refund status.
4. For cancellation requests with no original payment verified, verify that the review record has no amount and the provider cancellation completes.
