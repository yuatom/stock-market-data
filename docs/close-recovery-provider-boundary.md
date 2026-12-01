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
