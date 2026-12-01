# Close recovery: provider-attempt boundary

This is a draft code boundary, not a hosted rollout. Direct CLI and the existing
workflow still use existing behavior when no trusted permit callback is supplied.

1. Keep the existing `market-data-collector` workflow concurrency and its
   private Store checkout/auth. Authenticate the exact workflow, attempt 1,
   pinned collector revision, target Close session, and Store origin in the
   hosted caller. Do not admit pre-cutover sessions automatically: those
   `close_retry`/`close_final` runs could have reached a supplier without a
   durable record. Manual/re-runs that could bypass the permit must not coexist
   for an enrolled session.
2. The hosted job owning the existing `python scripts/collect_market_data.py`
   invocation must inject the shared permit for its enrolled `close_retry`
   and `close_final` paths. Reserve via `reserve_existing_retry` using the
   exact batch selected at the supplier boundary. `close` (the original
   acquisition) is unchanged and its independently authenticated outcome
   must explicitly prove it stopped before provider access for auto recovery.
3. The hosted automated sibling must require certificate-quality evidence of
   that original stop and authenticated, unchanged gap/Store proof. Use the
   same session ref via `reserve`; only that process's fresh ACK permits the
   exact verified empty-symbol batch. Do not call the legacy reservation again
   in the winner; its reservation already occupies the shared ref.
4. Setup, local target validation, or an empty/no-op batch never claim the ref.
   From the instant a fresh ACK is granted, missing rows/snapshots, supplier
   errors, cancellation/runner loss, or uncertain ACK do not release it. A
   safe pre-boundary failure leaves no ref. If advanced retries are needed
   after a request was attempted, they remain an explicit separate policy;
   automatic recovery must not silently repeat that provider attempt.

Rollout needs a witnessed cutover and a hosted read-only integration test with
mocked providers, then user-authorized production enrollment. Historical and
maintenance entries are not made automatic by this boundary.

## Existing scheduled retry adapter

Leaving repository Actions variable `CLOSE_RETRY_CUTOVER` unset is the default;
existing retries, initial Close, and all other modes use the existing entrypoint.
When a valid `YYYY-MM-DD@<exact-compute-main-sha>` value is present, pre-cutover
sessions still use legacy behavior. At and after the date, only attempt 1 of
the exact main Market Data Collector schedule and corresponding cron can obtain
the CAS. The configured SHA is the immutable witnessed cutover commit. It
must be a known Git commit ancestor of the exact current event SHA; the event,
calling workflow SHA, resolved contract SHA, and local checkout must all match. The already-authenticated
private Store must remain at its exact input SHA locally and remotely across
reservation; use the existing quiet Git credential envelope, not a new secret.

Candidate operator procedure (do not execute as part of code review):

- Stage the merged commit with no variable set. Exercise the caller/schedule
  contexts and private Git CAS on disposable inputs with fake providers.
- Before the first opted-in US session, confirm no in-flight unguarded attempt
  can target it and inventory Compute, Store, and relay dispatch paths. Do not
  arm an automatic sibling while any of those paths can bypass this permit.
- To enroll existing **scheduled retries only** after that witness:
  `gh variable set CLOSE_RETRY_CUTOVER -R yuatom/stock-market-data --body "<first-eligible-ET-session>@<exact-main-commit>"`.
  Later main descendants do not require a repin; mismatched event/checkout
  identity or unknown/unrelated history stops only opted-in retries. This
  variable alone never dispatches work.
- For rollback, stop new auto-recovery admission first (not wired by this
  change), drain or cancel queued guarded callers, then wait until the affected
  sessions can no longer be retried before deleting the variable:
  `gh variable delete CLOSE_RETRY_CUTOVER -R yuatom/stock-market-data`.
  To stop attempts immediately without reopening a possibly consumed claim,
  replace the value with a nonempty invalid hold sentinel (e.g. `hold`) until
  the drain is verified. Never delete private claim refs as rollback.


A verified partial Store publication is not an unknown acknowledgment. Preserve
the exact published observations as usable data and report the remaining gaps;
the publication proves which observations were stored, not which supplier
requests were attempted. An uncertain CAS or publication acknowledgment never
authorizes another fetch: inspect the private ref and published data read-only.
The one-use automatic gate does not yet prove a disjoint retry scope after a
partial write. Keep this rollout disabled where existing same-session retry
policy must continue after verified partials; before enabling, carry forward
authoritative attempted-symbol/transport state and admit only a demonstrably
nonoverlapping continuation, or use explicit reviewed maintenance. Do not
infer 'never requested' from an empty row or delete the occupied claim.
