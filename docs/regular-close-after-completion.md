# Event-driven Close after a proven stopped original

Independent of the existing scheduled Close lane. Do not set
`CLOSE_COMPLETION_RECOVERY_ENABLED` until this exact revision passes hosted
mock-provider acceptance and rollout review. Existing `CLOSE_RETRY_CUTOVER`
also applies, and scheduled/explicit owners are unchanged with this flag off.

This accepts only the owned `collector-requests` original, same ET trading
session, exact current Compute contract, exact valid control request and
GitHub attempt-one job proof that Collect and Verify were both skipped.
Success, possible provider transport, PRE and unrelated originals cannot
admit a provider request. The existing private Store checkout binds an exact
snapshot and target date. Only its exact empty symbols enter the existing
Close retry mode, and every permitted symbol contends with the existing
scheduled/direct producer on the same durable fence. Unknown acceptance
does not permit an automatic resend. The original Nasdaq/Twelve fallback
sequence stays intact; both suppliers recheck the exact event date and market
window immediately before transport, including after any Twelve credit wait.
A new snapshot uses the existing Store proof publisher with a single exact-base
push attempt. No snapshot means no market data/inventory/proof changes. If a
completed Twelve response advanced the private credit ledger, only that exact
validated monotonic ledger delta and its distinct credit-only manifest can
publish, using the existing exact-output manifest verifier and Store
readback; it is never reported as a new Close market-data snapshot.

Do not run a live failure simulation just to test enrollment; use synthetic
GitHub metadata, disposable Git and fake providers. A verified draft does not
enable rollback or recovery automatically. To return to scheduled only,
remove or set false the dedicated flag; do not clear shared attempt refs.
