# Reviewed historical daily price correction candidate

This is a local preparation and verification primitive for an already
approved field-level correction, not a scheduled or production writer. The
operator must authenticate the approval and both provider receipts out of band
before calling it. A Git hash or a provider label is not proof that a provider
made the observation. The callback is required, receives the exact immutable
scope (including both immutable Git evidence locators, before-image SHAs and
canonical field approvals), and must return exactly true. Do not expose it
through a caller-controlled input, CLI flag, or environment variable.

Only existing OHLC values on up to three recent rows in the active regular
daily shard of a legacy USD series may change. Confirm each field at cent
precision in original retained and independent normalized evidence; keep
the retained number and old values of every other field. For native bounded
responses, compare all existing dates from the first returned date through
the series tail, including any sealed overlap. A missing date inside that
range still fails. Dates earlier than the retained window remain unchanged.
A row carrying exact missing-volume preimage proof cannot be corrected by
this operation; that proof and neighboring usable rows stay untouched. No date is added,
no volume is changed, and explicitly versioned corporate-action series use a
different route. This does not change ordinary EOD behavior.

`prepare_candidate` uses an isolated Git index to create a single-parent
candidate, leaving all refs and the working tree untouched. It archives the
exact prior series index and active shard bytes, adds the bound audit,
materializes an exact-output manifest and independently re-derives all output
bytes. The prior snapshot's immutable evidence must remain available; scopes
and approvals stay in the private owner surface.

`install_local_candidate` independently revalidates the candidate, then
optionally installs it in an exact, pre-created local review ref using atomic
compare-and-swap against the original Store base. It cannot write to a remote,
update a branch, or modify the production ref. An existing different value or
absent review ref fails without overwriting it.

A production writer must separately bind the authenticated deployment approval,
current production ref and verified candidate; do not publish this candidate
using special-case operators, cleartext provider labels, or direct file
uploads. Publication requires exact CAS semantics at the original base,
manifest and durable Store readback, and runtime consumer verification.

## Reusable publisher boundary

The existing `push_proof_store_commit` and `verify_store_publication` can
transport this exact format; they do not authenticate the operator or the
evidence. In an isolated owner checkout, first authenticate the actual
execution surface and repository, verify the approved candidate with the
immutable scope, check out that exact commit with no edits, check the exact
output closure, and use `push_exact(..., attempts=1)` followed by
`verify_publication(..., required_manifest=...)`. A differing live base,
unconfirmed receipt, or changed source stops the attempt; do not repin,
force-push or retry automatically. This composition is tested with temporary
local Git repositories only. The default-off caller below additionally uses atomic publication of its Store and claim refs.

## Current retained collector packets

The native ordinary price-only packet is accepted by its exact Git identity
and exact content-addressed producer path. The adapter does not rewrite or
relabel the packet. It requires the packet's verified New York/USD/1-day
listing identity and an actual returned split-adjustment field; a documented
default alone cannot identify the basis of a correction. An independent
authenticated packet with schema version 2 must have the same
`venue_basis_identity` (MIC, exchange, adjustment). The report archives the
original source commit/path/blob, not a derived copy. Legacy preparation
fixtures with the original schema remain accepted by the generic core; a
source label alone never authenticates either route. The correction date
precedes the native packet's execution day.

`scripts/reviewed_daily_price_correction_owner.py` additionally binds a
private Ed25519 owner permit to one exact release, Store repository ID, Git
before-images, both original evidence locators, request and revision digest.
It uses the existing signature verifier with a separate purpose/domain,
never repurposes the narrow historical supplement key, and requires
purpose-specific trust enrollment. The retained reconciliation workflow contains a separate owner-only manual
operation. It is inert by default and no correction key is enrolled. There is
no public input beyond a salted receipt commitment, no scheduled call and no
provider request. The issuer must verify
licensed source receipts and the actual private publisher before an approval
can be used. The existing exact publisher and strict reader are exercised
against a disposable bare Git origin, not production.

The owner operation reuses the collector concurrency group and exact Git
transport. The private receipt is an exact child of the live Store base; it
adds only the dispatch envelope, signed permit payload, signature and canonical
revision bytes. Both sources have their own exact protected archive refs.
The approved base must already have its durable Store tag. Immediately before
writing, revalidate Compute main, permission window and private refs. One atomic
CAS publishes Store main (a verified single-parent fast-forward), the retention
tag and the stable request claim. Confirm exact remote refs, outputs and claim;
uncertain acknowledgement stops without repeat. This code does not itself grant
permission to enroll a key, create a production receipt, or enable the operation.
