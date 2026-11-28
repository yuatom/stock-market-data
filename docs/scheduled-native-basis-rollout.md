# Ordinary EOD and standalone native SOXX: release boundary

The existing 07:05 New York workflow finishes the ordinary job before the
optional independent native job. Both use the unchanged Store writer
serialization group. The automatic native job requires ordinary success
**and** a positive durable budget handoff. The ordinary writer snapshots the
exact staged ET-day budget blob (or explicit absence for a no-op) privately
before publication; the existing durable verifier must succeed and the
verified commit must retain exactly that expectation. The existing EOD output
manifest must also have been supplied to that verifier to emit the handoff;
this does not add a repeated verification or change other modes. A generic success,
failed publication, missing proof, or ledger mismatch cannot allow native
capture: the ordinary process may already have called the shared supplier. A failed or held native job cannot invalidate a completed
ordinary job. The ordinary denominator excludes SOXX and does not prove it
complete. The finite native path never falls back to the legacy daily collector
when the native catalog is missing or an authorization is stale.

The scope variable's presence means configured, not valid or runnable. The
credential-free summaries run as steps within the two existing jobs (no extra
runner). Ordinary records native scheduling as `unconfigured`, `not_started`,
`pending_separate_job`, `held_ordinary_budget_unconfirmed`, or `unknown`; native reports its separate terminal
`held`, `failed`, `cancelled`, `unknown`, or `complete` when its job has
started and its summary step ran. Pending plus absent native terminal output
is not completion. Workflow cancellation may prevent a summary, so the host's
run state remains authoritative for cancellation. Summary never derives
`complete` from a successful job alone. Even `complete` is a workflow result, not a substitute
for the exact admitted Store and consumer receipt.

## Conditional release: do not call the scheduled lane restored without evidence

1. Verify the actual new source under the real scheduled reusable job:
   original caller repository/workflow/path, actual event and 07:05 cron,
   actual internal job identity, owner and first attempt. A manually forged
   event or synthetic run does not prove this.
2. Verify the exact current release-scoped private grant/receipt, eligible
   market dates, configured Actions capability and strictly included provider
   account/cost. These are independent of the ordinary collector.
3. In the intended timing/queue envelope prove that the ordinary job releases
   the writer serialization lane while the native slot is still eligible and
   the independently required 120-second pre-provider runway is available.
   Existing slot and provider eligibility checks are authoritative. Queueing
   and code merge never enlarge them.
4. Confirm the native path's provider claim, post-verifier and Store readback
   only for a separately authorized real run. No automatic retry, extra
   provider calls, backdated authorization or invented output on uncertainty.

If step 3 cannot be met, treat automatic native as not ready. For a data date
that already has an exact eligible separate owner authorization, the existing
`daily_basis_only` manual lane is the independent supported option; it still
shares the writer lock, and still needs exact maturity/account/slot and
one-claim evidence. Do not use it to sidestep an unresolved ordinary
provider/debit publication failure for that accounting day. A distinct protected schedule would require an explicit
policy/slot change, not a timestamp inferred from queue start. Do not disable
the no-SOXX fence or re-add a native receipt requirement to the ordinary job.
