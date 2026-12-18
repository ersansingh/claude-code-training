# Engineering Spec: Stripe Subscription Billing

| Field | Value |
|---|---|
| Status | Draft for engineering review |
| Date | 2026-12-17 |
| Product | B2B SaaS Analytics Platform |
| Payment provider | Stripe (Billing, Checkout, Customer Portal, Invoicing, Smart Retries) |

---

## 1. Summary

Add self-serve subscription billing to the analytics product using Stripe. Customers (organizations) choose one of three plans (Starter, Growth, Enterprise), billed monthly or annually, with a 14-day free trial. Growth is priced per seat. Stripe generates and emails invoices. Org admins can upgrade or downgrade, with proration. Failed payments go through a dunning process that ends in restricted access if it is not resolved.

## 2. Goals and Non-Goals

### Goals
- Let customers start a trial, subscribe, and pay with no help from sales (Starter and Growth).
- Treat Stripe as the source of truth for billing state, and keep a synced local copy for entitlement checks.
- Enforce plan entitlements (features, seat limits) inside the product.
- Recover failed payments automatically through dunning.
- Give finance accurate invoices, tax handling and revenue reporting.

### Non-Goals (this phase)
- Usage-based or metered billing (for example, billing per event ingested).
- Multiple currencies beyond USD (see Open Questions).
- Payment by ACH, SEPA or wire for self-serve plans. Enterprise may use invoiced terms out of band.
- Reseller or partner billing, coupons marketplace, affiliate program.
- Migrating existing customers on legacy contracts. This needs its own plan.

## 3. Assumptions

These fill gaps in the brief. Please confirm or correct them in review.

| # | Assumption |
|---|---|
| A1 | The billing entity is the **Organization** (workspace), not the individual user. One Stripe Customer per org. |
| A2 | Only users with the **Org Admin** role (or a new **Billing Admin** role) can view or change billing. |
| A3 | Starter and Growth are self-serve. Enterprise is **sales-assisted**: custom price, created by Sales/Ops in Stripe, with a "Contact sales" call to action in the app. |
| A4 | Starter is a flat price with a fixed seat cap. Growth is per seat with a minimum seat count. Enterprise is a custom contract with seat count negotiated. |
| A5 | The trial gives **Growth-level** features, needs **no credit card** at signup, and is allowed **once per org**. |
| A6 | Annual plans are billed upfront for the year, at a discount against monthly (placeholder: 2 months free). |
| A7 | Upgrades take effect immediately with proration charged right away. Downgrades take effect at the **end of the current billing period** (no refund). |
| A8 | Stripe Tax handles sales tax and VAT. |
| A9 | Card payments only for self-serve, through Stripe Elements or Checkout (keeps us in PCI SAQ-A scope). |
| A10 | Dunning window: Stripe Smart Retries over **14 days**, then the subscription is marked unpaid and the org goes **read-only**. Data is kept for 90 days after that. |
| A11 | Prices are in USD only. |

## 4. Plans and Pricing Model

Prices below are **placeholders** for Product and Finance to finalize.

| Plan | Billing model | Monthly | Annual | Seats | Key entitlements (placeholder) |
|---|---|---|---|---|---|
| Starter | Flat | $49/mo | $490/yr | Up to 3 included, hard cap | 3 dashboards' worth of core analytics, 90-day data retention, email support |
| Growth | Per seat | $25/seat/mo | $250/seat/yr | Min 3, no max | All Starter features plus unlimited dashboards, 1-year retention, integrations, API access |
| Enterprise | Custom | Custom | Custom | Contracted | All Growth features plus SSO/SAML, audit logs, custom retention, SLA, dedicated support |

### 4.1 Stripe catalog setup
- One Stripe **Product** per plan: `starter`, `growth`, `enterprise`.
- **Prices** for each product, one per interval: `starter_monthly`, `starter_annual`, `growth_seat_monthly`, `growth_seat_annual`. Growth prices use `per_unit` billing with `quantity = seats`.
- Enterprise prices are created per customer by Sales/Ops, tagged with `metadata.plan = enterprise`.
- Price IDs are kept in config (per environment), never hard-coded. Each Price carries metadata: `plan`, `interval`, `version`.
- Entitlements are defined in our own code or config, keyed by `plan`, not read from Stripe. This keeps feature gates fast and testable.

## 5. Personas

| Persona | Needs |
|---|---|
| Org Admin / Billing Admin | Start a trial, pick a plan, enter payment, manage seats, change plan, download invoices, update card |
| Member (non-admin) | No billing access. Sees a clear message when a limit is hit ("Ask your admin to upgrade"). |
| Finance / Ops (internal) | Accurate invoices, tax, revenue reports, ability to set up Enterprise deals, issue credits and refunds |
| Support (internal) | See an org's billing state, extend trials, comp accounts, diagnose failed payments |

## 6. User Stories

1. As an admin, I can sign up and start a 14-day trial without entering a card.
2. As an admin, I see how many trial days are left and get reminders before the trial ends.
3. As an admin, I can choose Starter or Growth, monthly or annual, and pay by card.
4. As an admin on Growth, I can add or remove seats, and I see the prorated cost before I confirm.
5. As an admin, I can upgrade (Starter to Growth, monthly to annual) and the change takes effect right away.
6. As an admin, I can downgrade, and the change takes effect at the end of my billing period.
7. As an admin, I receive every invoice by email and can download past invoices in the app.
8. As an admin, I am told when a payment fails and can update my card in one click.
9. As an admin, I can cancel, and keep access until the end of the paid period.
10. As an Enterprise prospect, I can contact sales from the pricing page.
11. As a support agent, I can see an org's subscription status and extend its trial.

## 7. Functional Requirements

### 7.1 Customer and subscription lifecycle
- **FR-1** On org creation, create a Stripe Customer (lazily is fine, at trial start at the latest) with `metadata.org_id`. Store `stripe_customer_id` on the org.
- **FR-2** On trial start, create a Stripe Subscription on the Growth monthly price with `trial_period_days = 14`, `trial_settings.end_behavior.missing_payment_method = cancel` (or `pause`, see OQ-3), and `payment_behavior = default_incomplete`.
- **FR-3** Allow one trial per org. Block repeat trials by org ID and by email domain heuristics (flag for support review rather than hard block).
- **FR-4** The org's local subscription state must be one of: `trialing`, `active`, `past_due`, `unpaid`, `canceled`, `incomplete`, `incomplete_expired`, `paused`. Map these directly from Stripe.
- **FR-5** Choosing a plan during or after the trial uses **Stripe Checkout** (subscription mode) or an embedded Payment Element. The choice is OQ-1, with Checkout recommended for v1.
- **FR-6** If a payment method is added during the trial, the subscription moves to the chosen plan at trial end with no gap in access.
- **FR-7** Cancellation sets `cancel_at_period_end = true`. Admins can reactivate before the period ends.

### 7.2 Trial
- **FR-8** Trial reminder emails go out 7 days, 3 days and 1 day before trial end (Stripe sends `customer.subscription.trial_will_end` 3 days before; we send the others ourselves).
- **FR-9** An in-app banner shows the trial days left to admins.
- **FR-10** When a trial ends with no payment method, the org moves to a **locked** state: read-only dashboards, ingestion paused or kept per OQ-4, and a prompt to subscribe.
- **FR-11** Support can extend a trial (update `trial_end` in Stripe) through an internal admin tool, with the action logged.

### 7.3 Seat-based pricing (Growth)
- **FR-12** Subscription `quantity` equals the number of billable seats. A billable seat is an active user, plus pending invites (see OQ-5).
- **FR-13** Adding a seat (invite accepted, or admin raises the seat count) updates quantity with `proration_behavior = create_prorations`. The prorated charge goes on the next invoice. Option: invoice immediately once it passes a threshold (OQ-6).
- **FR-14** Removing a seat lowers quantity at the next renewal, with no mid-period credit, so users cannot game the system by adding and removing seats. Show this clearly in the UI.
- **FR-15** Enforce the minimum seat count (3) on Growth.
- **FR-16** Starter enforces a hard cap of 3 users. Inviting a 4th user shows an upgrade prompt.
- **FR-17** Before confirming a seat change, show a preview of the prorated amount using the Stripe `invoices.createPreview` (upcoming invoice) API.

### 7.4 Upgrades and downgrades with proration
- **FR-18** **Upgrade** (Starter to Growth, Growth to Enterprise through sales, monthly to annual): apply right away with `proration_behavior = always_invoice`, so the prorated difference is charged at once. Entitlements unlock as soon as payment succeeds.
- **FR-19** **Downgrade** (Growth to Starter, annual to monthly): schedule for the period end using a **Subscription Schedule**. Entitlements stay until then.
- **FR-20** A downgrade to Starter is blocked while the org has more than 3 active users or uses Growth-only features beyond Starter limits. The UI lists what must change first.
- **FR-21** Every plan change shows a confirmation screen with: new price, proration amount, effective date and next invoice date.
- **FR-22** Only one pending scheduled change at a time. A new change replaces the pending one.
- **FR-23** If the upgrade payment fails, the plan change is reverted (use `payment_behavior = pending_if_incomplete`) and the admin sees an error.

### 7.5 Invoicing
- **FR-24** Turn on Stripe automatic invoice emails and receipt emails for paid invoices, sent to the billing email on the Stripe Customer.
- **FR-25** Admins can set the billing email, company name, address and tax ID (VAT/GST) in the app. These sync to the Stripe Customer.
- **FR-26** The billing page lists invoices (date, number, amount, status) with links to the hosted invoice page and PDF.
- **FR-27** Invoices show the company's legal entity, tax ID and correct tax lines (Stripe Tax).
- **FR-28** Enterprise customers can be set to `collection_method = send_invoice` with net-30 terms.

### 7.6 Dunning (failed payments)
- **FR-29** Turn on Stripe **Smart Retries** with a 14-day retry window (up to 4 attempts, configured in the Stripe dashboard).
- **FR-30** On `invoice.payment_failed`, set the org to `past_due`, email all billing admins (Stripe failed-payment email plus our own), and show a persistent in-app banner with a link to update the card.
- **FR-31** Full product access continues during `past_due` (grace period).
- **FR-32** Turn on Stripe's emails for expiring cards and for payments that need 3DS authentication.
- **FR-33** If all retries fail, Stripe sets the subscription to `unpaid` (configured: "mark as unpaid", not cancel). The org then becomes **read-only**: no new dashboards or queries, and ingestion is kept or paused per OQ-4.
- **FR-34** When an outstanding invoice is paid (`invoice.paid`), restore full access within 1 minute.
- **FR-35** If an org stays `unpaid` for 90 days, cancel the subscription and start the data-retention and deletion policy, with email notice at 60 and 85 days.
- **FR-36** Updating the card through the in-app flow or the Customer Portal should retry the open invoice right away.

### 7.7 Self-service billing management
- **FR-37** A billing settings page (admins only) shows: current plan, interval, seat count, next invoice date and amount, payment method (brand and last 4 digits), status, and invoices.
- **FR-38** Use the Stripe **Customer Portal** for payment method updates and invoice history. Plan changes go through our own UI so we can enforce FR-20 and the downgrade rules. The portal's plan-switching option is disabled, or limited to match these rules.

### 7.8 Webhooks and sync
- **FR-39** A webhook endpoint `/webhooks/stripe` verifies Stripe signatures and handles at least these events:
  - `customer.subscription.created`, `.updated`, `.deleted`, `.trial_will_end`, `.paused`, `.resumed`
  - `invoice.created`, `.finalized`, `.paid`, `.payment_failed`, `.payment_action_required`, `.upcoming`
  - `checkout.session.completed`
  - `customer.updated`, `payment_method.attached`
  - `subscription_schedule.updated`, `.released`, `.completed`
- **FR-40** Webhook processing is **idempotent**: store processed `event.id` values and skip duplicates.
- **FR-41** Process events asynchronously (enqueue and return 2xx quickly). Handle events that arrive out of order by re-fetching the subscription from Stripe rather than trusting the event payload order.
- **FR-42** A nightly reconciliation job compares local subscription state with Stripe for all orgs and alerts on mismatches.
- **FR-43** All Stripe API calls that change state send an `Idempotency-Key`.

### 7.9 Entitlements
- **FR-44** One entitlement service answers `can(org, feature)` and `limit(org, resource)` from the local plan and status. It never calls Stripe synchronously on a request path.
- **FR-45** Status-based gates: `trialing`/`active`/`past_due` give full access for the plan; `unpaid`/locked trial give read-only; `canceled` (after period end) gives no access beyond the export page.
- **FR-46** Cache entitlements and invalidate the cache on every subscription webhook.

### 7.10 Internal tools
- **FR-47** The internal admin view shows each org's Stripe customer, subscription, status, plan, seats and recent invoices, with a deep link to the Stripe dashboard.
- **FR-48** Support actions: extend trial, apply a credit or coupon, comp the account (100% coupon), force a re-sync. Every action is written to an audit log.
- **FR-49** Sales/Ops create Enterprise subscriptions in Stripe with `metadata.org_id`. Our system links and provisions them from the webhook.

### 7.11 Notifications summary

| Trigger | Channel | Sent by |
|---|---|---|
| Trial started | Email | Us |
| Trial ends in 7d / 3d / 1d | Email + banner | Us (3d can use Stripe's event) |
| Subscription activated | Email (receipt) | Stripe |
| Invoice finalized or paid | Email + PDF | Stripe |
| Payment failed | Email + banner | Stripe + us |
| Card expiring | Email | Stripe |
| 3DS action required | Email | Stripe |
| Plan change confirmed | Email | Us |
| Access restricted (unpaid) | Email + banner | Us |
| Cancellation scheduled or done | Email | Us |

## 8. Data Model (proposed)

```
organizations
  + stripe_customer_id        text unique
  + billing_email             text

subscriptions
  id                          uuid pk
  org_id                      fk -> organizations (unique, one active)
  stripe_subscription_id      text unique
  plan                        enum(starter, growth, enterprise)
  interval                    enum(month, year)
  status                      enum(trialing, active, past_due, unpaid, canceled, incomplete, incomplete_expired, paused)
  seat_quantity               int
  trial_end                   timestamptz null
  current_period_start/end    timestamptz
  cancel_at_period_end        bool
  pending_plan / pending_interval / pending_effective_at   nullable (from schedules)
  updated_from_stripe_at      timestamptz

stripe_events
  event_id                    text pk
  type                        text
  received_at, processed_at   timestamptz
  status                      enum(pending, processed, failed)
  error                       text null

billing_audit_log
  id, org_id, actor_id, action, before jsonb, after jsonb, created_at
```

Invoices are **not** copied locally in v1. They are read from Stripe on demand and cached.

## 9. API Endpoints (internal, for the web app)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/billing` | Current plan, status, seats, next invoice preview |
| POST | `/api/billing/checkout` | Create a Checkout Session for plan + interval |
| POST | `/api/billing/preview-change` | Proration preview for plan, interval or seat change |
| POST | `/api/billing/change-plan` | Apply an upgrade or schedule a downgrade |
| POST | `/api/billing/seats` | Update Growth seat quantity |
| POST | `/api/billing/cancel` / `/reactivate` | Cancel at period end, or undo |
| POST | `/api/billing/portal` | Create a Customer Portal session |
| GET | `/api/billing/invoices` | List invoices (paged) |
| PUT | `/api/billing/details` | Billing email, address, tax ID |
| POST | `/webhooks/stripe` | Stripe webhook receiver |

Every endpoint except the webhook requires the Org Admin or Billing Admin role.

## 10. Non-Functional Requirements

- **NFR-1 Security / PCI:** card data never touches our servers (Stripe Elements, Checkout, Portal). Target PCI SAQ-A. Stripe secret keys live in the secrets manager and are rotated every year. Restricted API keys are used where possible.
- **NFR-2 Webhook security:** verify every signature. Reject events older than 5 minutes (tolerance). Separate signing secrets per environment.
- **NFR-3 Reliability:** webhook handler returns 2xx in under 2 seconds (p99). Failed processing retries with backoff, and goes to a dead-letter queue after 5 attempts, with an alert.
- **NFR-4 Consistency:** local state converges with Stripe within 60 seconds of an event, and the nightly reconciliation finds zero unexplained drift.
- **NFR-5 Performance:** entitlement checks under 5 ms p99 (served from cache). The billing page loads in under 1.5 seconds p95.
- **NFR-6 Availability:** a Stripe outage must not block the product for paying customers. Entitlements fall back to the last known local state. Billing changes show a friendly "try again later" message.
- **NFR-7 Auditability:** every billing change (by a user, support or a webhook) is recorded in `billing_audit_log`.
- **NFR-8 Observability:** dashboards and alerts for webhook failure rate, payment failure rate, dunning recovery rate, reconciliation mismatches, and trial-to-paid conversion.
- **NFR-9 Compliance:** Stripe Tax is turned on. Invoices meet EU VAT rules (reverse charge when a valid VAT ID is given). Billing data is retained per the finance policy (7 years for invoices, which live in Stripe).
- **NFR-10 Environments:** Stripe test mode for dev and staging, live mode for prod. Catalog setup is scripted (IaC or a seed script) so every environment matches.
- **NFR-11 Accessibility:** billing UI meets WCAG 2.1 AA.

## 11. Edge Cases

| Case | Expected behavior |
|---|---|
| Admin upgrades during trial | Trial ends at once and the paid subscription starts (or the trial keeps running and billing starts at trial end: see OQ-2) |
| Seat added on the last day of the period | Small prorated charge on the next invoice |
| Downgrade scheduled, then upgrade requested | Pending downgrade is cancelled and the upgrade applies at once |
| Payment needs 3DS during an upgrade | Subscription stays `incomplete`, admin is sent to the authentication flow, and the change is reverted if it is not done within 23 hours |
| Org deleted with an active subscription | Cancel the subscription at once with no refund (Finance to confirm) |
| Duplicate or out-of-order webhooks | Idempotent skip, and re-fetch current state from Stripe |
| Stripe Customer deleted manually in the dashboard | Reconciliation flags it and alerts support |
| Annual to monthly switch | Scheduled at the annual renewal date |
| Refund requests | Manual, through the Stripe dashboard by Finance. No in-app refunds in v1 |
| Card fails after a proration charge on upgrade | Revert the plan change (FR-23) |

## 12. Analytics and Success Metrics

- Trial-to-paid conversion rate (target: set baseline in the first 30 days).
- Involuntary churn rate. Target: dunning recovers 40% or more of failed payments.
- Upgrade and downgrade rates, and expansion MRR from seats.
- Billing-related support tickets per 100 customers (should fall after launch).
- Product events: `trial_started`, `plan_selected`, `checkout_completed`, `plan_changed`, `seat_changed`, `payment_failed`, `payment_recovered`, `subscription_canceled`.

## 13. Rollout Plan

1. **Phase 0, setup:** Stripe account config, catalog seed script, Stripe Tax, email branding, Smart Retries settings.
2. **Phase 1, core:** customer and subscription creation, trial, Checkout, webhooks, entitlement service, billing page (read-only).
3. **Phase 2, self-serve changes:** upgrade and downgrade, seats, proration previews, Customer Portal, cancellation.
4. **Phase 3, dunning and hardening:** dunning states, read-only mode, reconciliation job, internal admin tools, alerts.
5. **Launch:** behind a feature flag. Turn on for new signups first, then roll out widely. Existing customer migration is a separate project.

## 14. Testing Requirements

- Unit tests for the entitlement service and for the status-to-access mapping.
- Integration tests against Stripe test mode, using **Test Clocks** to simulate trial end, renewals, proration and dunning retries.
- Webhook replay tests (duplicates, out-of-order events) with the Stripe CLI.
- Test cards for: success, decline, insufficient funds, 3DS required, expiring card.
- An end-to-end test for each user story in section 6.

## 15. Open Questions

| # | Question | Owner |
|---|---|---|
| OQ-1 | Stripe Checkout (hosted) or an embedded Payment Element for plan purchase? (Recommendation: Checkout for v1.) | Eng + Design |
| OQ-2 | Upgrading during the trial: end the trial at once, or keep the trial and start billing at the original trial end? | Product |
| OQ-3 | When a trial ends with no card: cancel the subscription, or pause it so it can be resumed? | Product |
| OQ-4 | In read-only or locked state, do we keep ingesting customer data (so no data is lost) or pause ingestion? | Product + Eng |
| OQ-5 | Do pending invites count as billable seats? | Product |
| OQ-6 | Charge mid-period seat additions at once, or on the next invoice? | Finance |
| OQ-7 | Final prices, annual discount, Starter seat cap, Growth seat minimum. | Product + Finance |
| OQ-8 | Currencies other than USD needed at launch? | Finance |
| OQ-9 | Is the trial only on Growth, or can users pick the plan they trial? | Product |
| OQ-10 | Do we need a Billing Admin role separate from Org Admin? | Product |
| OQ-11 | Refund policy for annual plans cancelled mid-term. | Finance + Legal |
| OQ-12 | Data retention and deletion timeline after cancellation. | Legal |

## 16. Glossary

- **Proration:** a partial charge or credit for the part of a billing period after a plan or quantity change.
- **Dunning:** the process of retrying failed payments and telling the customer about them.
- **Smart Retries:** Stripe's ML-timed retries for failed payments.
- **Subscription Schedule:** a Stripe object that plans future subscription changes, such as a downgrade at period end.
- **Test Clock:** a Stripe test-mode feature that simulates time passing for a subscription.
