# Plans and billing

Every workspace is on a plan. The plan sets how many questions it can ask each month, how many
people it can have (invitations count), and how many of its own datasets it can keep.

| Plan | Price a month | Questions a month | People | Datasets | Largest file |
|---|---|---|---|---|---|
| Free | ₦0 | 200 | 2 | 3 | 5 MB |
| Starter | ₦15,000 (placeholder) | 3,000 | 5 | 20 | 20 MB |
| Business | ₦45,000 (placeholder) | 20,000 | 25 | 50 | 20 MB |

**The prices are placeholders.** Set real ones with `BI_AGENT_PRICE_STARTER_NGN` and
`BI_AGENT_PRICE_BUSINESS_NGN` before taking money. The limits live in `src/bi_agent/billing.py`.

## Turning it on

1. Usage is always counted and shown on the "Plan and billing" page.
2. Limits are only enforced when `BI_AGENT_BILLING_ENFORCE=1`. Past a limit, the API answers
   `402` with a plain message that tells an owner to upgrade.
3. Online payments need a Paystack account. Put its secret key in `BI_AGENT_PAYSTACK_SECRET_KEY`
   (start with the `sk_test_` key) and set `BI_AGENT_PUBLIC_URL` to the app's real address.
4. In the Paystack dashboard, set the webhook URL to
   `https://<your address>/v1/billing/paystack/webhook`, and copy its webhook signing secret
   (`whsec_...`) into `BI_AGENT_PAYSTACK_WEBHOOK_SECRET`. The server then checks the newer
   `Paystack-Signature` header and refuses calls more than five minutes old. The older
   `x-paystack-signature` header, signed with the secret key, is still accepted as a fallback.

## How a payment works

1. An owner with a confirmed email picks a plan. The server records a pending payment and asks
   Paystack for a checkout page, then the browser goes to Paystack (only `*.paystack.com`
   addresses are accepted). No card details ever reach this server.
2. After paying, Paystack calls the webhook. The server checks the signature (HMAC-SHA512 with the
   secret key), that the amount and currency (NGN) match the pending payment, then adds 30 days to
   the plan. Paying early adds to the days left. Repeated webhooks don't add more days.
3. Paystack also sends the person back to the billing page, which asks Paystack directly in case
   the webhook is slow.
4. When paid days run out, there are 3 grace days, then the workspace goes back to Free. Its data
   stays; only the limits change.

Each payment is a one-off charge for 30 days. Automatic monthly renewal (Paystack subscriptions)
is a later step.

## Admin

Platform admins see each workspace's plan on the Admin page and can give a plan by hand for any
number of days, for pilots, bank transfers or refunds. Each change is in the audit log.

## Before charging real customers

- Agree prices and write terms of service, a privacy policy and a refund policy.
- Test the whole flow with Paystack's test keys and test cards.
- Switch to the live key only after that.
