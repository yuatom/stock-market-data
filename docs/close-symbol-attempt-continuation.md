# Close continuation: per-symbol attempt proof

The exact collector launches Nasdaq concurrently in `collect_regular_window`.
Regular Close and both legacy retry modes do not supply the dynamic
`durable_owner`. Its optional Twelve transport ledger does not account for
Nasdaq and cannot prove a symbol was never attempted. Collection diagnostics,
published capture rows and missing hints are all downstream of transport.

The candidate primitive elects a single caller for one trade date and symbol.
A fresh ACK permits the existing same-symbol primary/fallback sequence. An
existing ref, absent/unknown ACK, invalid authority, or a partially written
snapshot does not re-open the symbol. A separate never-fenced symbol can be
claimed, provided the same trusted migration boundary covers it. Existing
production routes and today's activation state are unchanged.

Integration still to do on the existing collector: every eligible competing
route on an enrolled session must go through the per-symbol fence just before
the actual Nasdaq worker dispatch, and fallback must use only a grant issued
to that invocation. Keep the existing initial ownership and explicit manual
maintenance semantics outside enrollment, and keep pre-cutover sessions out
of automatic continuation. Classify previously fenced/unverified items
separately from provider misses; build cumulative coverage from real captures,
without inventing observations or changing historical Store contents. Prove
success and abort/restart behavior using fake providers and disposable refs
before production rollout.

## Hosted scheduled retry integration

The default-off existing collector cron lane (`close_retry` 16:21/16:36 ET,
`close_final` 16:51 ET) now uses the primitive at each Nasdaq worker. Only a
fresh grant passes the same worker's fallback. The quiet Git envelope returns
one of four fixed value-free statuses. Fenced or unknown symbols stay missing
in the factual snapshot and are reported separately from supplier failure;
they do not block disjoint grants. An all-fenced cold batch changes no data
or proof files and succeeds as a no-op. An old batch marker for the same day
blocks migration of that day because overlap cannot be disproved.

Only activate the scheduled retry lane after the exact candidate is merged
and independently reviewed, and choose a future first enrolled ET session
without any in-flight old or out-of-band retries. Reuse the activation/hold
mechanism in the previous boundary guide. Existing scheduled retries still
intentionally repair holes left by ordinary primary Close, so this lane does
not prove that the original acquisition made no outbound call for a symbol.
Do not arm the separate event-driven recovery sibling, or any explicit-date
or private relay bypass, from this change alone. Its release still needs an
authenticated terminal original/control/Store proof and an inventory of all
dispatch paths sharing the fenced symbols. Never remove a private ref.

The exact Compute main scheduled primary Close at 16:06 ET also participates
when the switch is set, using the same session/symbol ref before provider
transport. A fenced symbol does not prevent other baseline symbols from
running. Compute direct owner dispatch and the authenticated `collector-requests`
Close owner participate on enrolled current ET dates. The latter binds its
push event and exact checked-out control revision, existing request resolver's
current Compute contract SHA, owner account, and private Store input. This
does not enroll another repository or trust unrecognized callers. Before
activation verify there are no separately pinned live alternate writers or
queued old invocations targeting the first enabled session. Maintain this
invariant if another repo later deploys a writer or overlapping Close route.

The live provider-backed `historical_context_repair` can touch the same window.
During enrollment it remains available for pre-cutover dates only; an enrolled
date must instead use the shared symbol-fenced route. This does not impact the
read-only retained reconstruction or earlier archival research. A malformed
activation/hold never lets a provider-backed maintenance call bypass the fence.

If no symbol is granted, an all-proven-fenced result is a successful no-op,
whereas unverified or refused authority is a visible failure without calling
either provider. In mixed batches a disjoint eligible grant is still processed.
Only a new snapshot generates a new metric proof; an existing readback is not
a reason to rewrite it. The legacy Twelve credit-ledger-only/no-snapshot
publication should remain independently monitored; it cannot release a
symbol's fence or masquerade as a new Close market snapshot.
