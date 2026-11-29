# Decision Note — Janki Patel

## What I investigated

- Read the backend (matching, eligibility, claims, webhooks, views, serializers) and the
  agent queue / Ops dashboard frontend end to end before changing anything.
- Reproduced every report against the seed and the running server: two agents claiming
  `lead-00001` at the same moment both got 200 (2 active claims); claiming `lead-00004`
  returned 500 but left the referral assigned with no `claim_succeeded`; `send_webhook.py
  --repeat 2` created two referrals and six offers; 69 seeded pending offers went to
  ineligible agents (a CO-only agent held TX offers); the dashboard ran 1,602 queries for
  314 referrals, and took 4.3s / 5.3MB at 3,014.
- Most reports traced to three root problems: no transactional boundary or locking on
  claims, eligibility treated as a score penalty and filtered only in the browser, and no
  mechanism to move a referral on after a decline or expiry.

## What I prioritized, and why (one commit per report, in this order)

1. **Report 3 — double assignment.** Explicitly forbidden by the pilot goal and directly
   customer-facing. Claim check-and-assign now runs in one transaction with the referral
   row locked; a partial unique constraint allows one active claim per referral; losers get
   409 and a `claim_conflicted` audit event.
2. **Report 5 — silent claim failures.** Same code path; agents were told "success" before
   the server answered. The claim commits first; a rejected notification is recorded as
   `notification_failed` and returned as a warning instead of a 500. The UI now waits for
   the response and shows the real outcome.
3. **Report 1 — out-of-state disclosure.** Legal/PII exposure. Eligibility is a hard filter
   in matching, re-checked live for the queue and under lock at claim time (incl.
   capacity); phone/email are no longer sent before a claim; referral detail is limited to
   Ops and the assigned agent.
4. **Report 2 — duplicate intake.** Retries carry a *new* `event_id`, so dedupe uses the
   upstream `external_id`, enforced by a unique constraint (survives restarts, multiple
   workers, concurrent deliveries). Referral + offers are created atomically.
5. **Report 4 — stalled referrals.** Directly the 10-minute metric. Decline refills
   immediately; a system-wide expiry sweep (`manage.py expire_offers`) refills, revives
   already-stalled referrals, and flags `matching_exhausted` for Ops.
6. **Report 6 — slow dashboard.** Operational visibility; cheap to fix. Prefetching,
   pagination and an on-demand timeline: 7 queries, 0.02s, 38KB at 3,014 referrals.

## What I intentionally deferred

- **Ranking:** agents with no history are scored as perfect performers (`None → 1.0`), so
  unproven agents top every list. This is a product decision, not a safety bug.
- **Ops override:** still ignores eligibility and capacity and isn't transactional.
- **Claimed referrals** stay pending in other agents' queues until they click (409) or the
  offer expires; withdrawing them on claim would be cleaner.
- No proactive alerting for `notification_failed` / `matching_exhausted`; no intake phone
  validation; no agent "my assigned referrals" view; no dashboard filters.

## Assumptions

- `external_id` identifies one customer request; later deliveries are ignored (audited),
  not treated as updates.
- A failed notification must not undo a committed claim (otherwise a bad phone number makes
  a referral unclaimable). The agent is told to contact the customer directly.
- Up to 3 concurrent offers per referral; an agent is never offered the same referral twice;
  stalled referrals are revived regardless of age (closed history is never touched).
- Customer **name** stays visible pre-claim (contact details do not).
- Existing bad data is resolved by migrations, not deleted: duplicate active claims keep the
  dashboard's assigned agent; duplicate referrals keep the assigned/earliest copy and close
  the rest. Both leave `ops_override` audit events.

## How I validated my work

- Test-first for each report: a failing test reproducing the bug, then the fix. Backend
  19 → 67 tests, frontend 7 → 13, including threaded race tests (claims and webhook
  deliveries) and a query-count test that fails if the dashboard regresses to N+1.
- Race tests repeated 10× to rule out passing by luck; each commit passes on its own.
- Re-ran each live reproduction after its fix, and ran migrations against a database
  containing the original bad data.

```bash
make test                     # everything
cd backend && ../.venv/bin/python -m pytest referrals/tests -v
# by report: test_claim_concurrency (3), test_claim_notifications (5),
# test_eligibility_enforcement (1), test_webhook_idempotency (2),
# test_offer_cascade (4), test_ops_dashboard_performance (6)
```

## AI usage

This was a joint effort between me and Claude (Claude Code). I set the direction: the order
of reports, the scope of each fix, the product calls listed under Assumptions, and
how the work was committed. Claude did much of the code reading, reproduction scripts,
tests and implementation. We worked through it report by report: reproduce, write a
failing test, fix, verify live, then review together before each commit.

Where Claude was wrong or unreliable, and how we caught it:

- Its first explanations of each report were guesses made before reading the code; we
  confirmed every cause against the seeded data and the running server before fixing.
- While splitting the work into per-report commits, its script dropped two Report 5 files;
  caught because the test count read 26 instead of 29, and fixed before committing.
- It wrote an agent-facing warning saying "Operations has been notified", which nothing
  actually does; caught on review and reworded.
- Its first dashboard change left an open timeline stuck on "Loading…" after an override;
  caught on review, fixed, and covered by a test.
- It once ran `make test` without Node on the PATH, so the frontend suite silently didn't
  run; caught because the frontend result line was missing from the output.

## Remaining launch risks

- **Must fix before launch:** agent capacity drifts. `active_referral_count` is only ever
  incremented, never decremented on release/close (and Ops reassignment doesn't count), so
  agents gradually become "at capacity" and stop receiving offers — now a hard rule.
- **Must have in production:** run `expire_offers` on a scheduler (every minute). Without
  it, expiry and refill only happen when someone loads a queue or the dashboard.
- Ops override bypassing eligibility (could assign an unlicensed agent).
- Notification is sent synchronously in the request; a slow gateway slows claims.
- Tested on PostgreSQL 16 locally (Docker setup uses 17); the locking relies on Postgres.
