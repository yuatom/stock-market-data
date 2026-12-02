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
does not permit an automatic resend. No-source/no-new-snapshot outcomes
do not persist or rewrite existing results; a new snapshot uses the same
Store proof publisher with a single exact-base push attempt.

Do not run a live failure simulation just to test enrollment; use synthetic
GitHub metadata, disposable Git and fake providers. A verified draft does not
enable rollback or recovery automatically. To return to scheduled only,
remove or set false the dedicated flag; do not clear shared attempt refs.
