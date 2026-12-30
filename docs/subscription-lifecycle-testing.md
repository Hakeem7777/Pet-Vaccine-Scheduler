# Subscription lifecycle validation (staging only)

The Pro Care integration now reconciles existing memberships against current provider records, not historical webhook payloads.

## Required staging webhook subscriptions
- Stripe: checkout.session.completed, customer.subscription.updated, customer.subscription.deleted, invoice.payment_succeeded, invoice.payment_failed. Also subscribe to invoice.paid and invoice.payment_action_required for recovery and action-required coverage.
- PayPal: PAYMENT.SALE.COMPLETED, BILLING.SUBSCRIPTION.ACTIVATED, BILLING.SUBSCRIPTION.UPDATED, BILLING.SUBSCRIPTION.PAYMENT.FAILED, BILLING.SUBSCRIPTION.SUSPENDED, BILLING.SUBSCRIPTION.CANCELLED, BILLING.SUBSCRIPTION.EXPIRED.

Use test/sandbox credentials and staging endpoints only. The code does not configure the provider dashboards. Verify event delivery there before production rollout.

## Access rules
- Stripe past_due, unpaid, and paused restrict Pro immediately. A paid USD invoice for the configured price's current subscription item and billing period can extend access. A new unverified period never extends access. A previously verified, unexpired local period may remain accessible while the provider reports active and the next invoice is unconfirmed.
- PayPal ACTIVE is insufficient on its own: the configured plan, account binding, verified $19.99 USD last payment, valid billing timestamps, no reported payment failures and no outstanding balance are required. A shifted billing date without a newer payment cannot extend access.
- Cancelled and expired local records cannot be reactivated by late events; a legitimate new Checkout attempt is needed.
- Provider read errors return a retryable webhook failure. Duplicates are processed once.

## Testing
CI uses signed mock Stripe webhook requests and sandbox-style PayPal mocked verification, with provider responses under test control. These verify state transitions rather than actually moving money or time. For end-to-end renewal confirmation, use a dedicated Stripe sandbox test-clock customer/subscription connected to a staging-only account, and the PayPal sandbox renewal workflow. The ordinary Stripe hosted Checkout flow does not attach a test clock to the new customer; do not assume an existing Checkout customer can be advanced. Do not use production events or live credentials for this test.

Verify the actual provider event deliveries and current period start/end on the user's staging dashboard. Confirm no further subscription charge after cancellation. Payment retries and multiple-cycle balances are governed by provider settings; atypical payments (including PayPal catch-up payments larger than one monthly charge) are not automatically recognized by the existing fixed-price verification and require review. Delayed initial PayPal activation before a local record exists still requires account-owned checkout verification; this change only reconciles existing subscriptions.
