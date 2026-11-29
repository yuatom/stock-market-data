# Retained daily append reconciliation

This is a distinct, explicit maintenance route, not a retry of `daily_baseline_rebase` or `daily_symbol_maintenance`. Its owners are `config/market-data-store.yaml`, `config/store-publication-durability.yaml`, and `schemas/retained-daily-reconciliation.schema.json`.

Source implementation, tests, review, merge, or a validated request do not authorize a production dispatch. An operator must separately approve the exact transaction before using the manual workflow. No schedule, automatic resume, provider request, debit or refund exists in this route.

## Deliberately fixed scope

The initial schema permits only the explicitly reviewed GLD case:

- Reviewed Store anchor: `33217ffbc356b1006605b9cd736e7be7fd116e18`.
- Retained candidate commit: `e2b6227de5d026e1d01216c3c5ed6a63c9d670ee`.
- Candidate tail blob: `e63ca19a19ae8b0f948a6b8c38eabda03127fb6a`.
- Six additions: November 2, 3, 4, 5, 6, and 9, 2026.
- All 310 existing records remain unchanged. The known October 30 volume disagreement is reported without values and resolved only by preserving the existing record; it is not silently accepted as a revision.

The reviewed anchor incorporates the separately reviewed metadata-only advances through `33217ffbc356b1006605b9cd736e7be7fd116e18`: close/close_retry publication and proof metadata, an existing close_retry receipt update, Nasdaq probe metadata, close_final publication metadata, and derived inventory. Each intervening commit was reviewed individually; GLD history, budget bytes and all other persisted market facts were unchanged. These existing metadata artifacts are preserved from the new anchor. This manual anchor update does not extend the automatic whitelist: receipt rewrites, Nasdaq probe updates and close_final updates after the anchor still require separate review. `base_advance_policy: nov10_close_artifacts_only_v1` permits only the narrow descendant validation below. Every GLD shard/index pin, retained source, addition digest, six-date scope and conflict/budget policy still matches the exact schema. This is not permission for arbitrary new baselines, symbols, dates, datasets or altered history. Unknown drift requires separate review and authorization.

The retained candidate is readable as an exact immutable object. This route does not claim that candidate was successfully published or that the failed original run succeeded. Existing request counters and historical receipts remain evidence of their original transactions.

## Manual execution surface

`.github/workflows/reconcile-retained-daily.yml` accepts only `workflow_dispatch` on Compute `main`. Its job uses the same `market-data-collector` concurrency group as existing writers, with cancellation disabled. The exact reviewed Compute SHA must match the event and checkout; the reviewed Store anchor and retained source candidate are checked out by validated exact SHA. No provider secret is exposed.

The workflow first validates the value-free request, then materializes private Store checkouts. Request input is passed through environment variables and quoted arguments, never interpolated into executable shell source. The retained candidate checkout does not persist write credentials. The Store checkout is the sole potential publication origin.

`--validate-request-only` validates input without Store writes and returns only the two exact checkout identities as JSON. The executing CLI separately enforces the official workflow/event/ref/Compute identity and clean pinned checkouts. Validation alone is not a successful operation or dispatch authorization.

The executing step disables inherited system and global Git configuration for its process and children, including the terminal verifier. This prevents runner-installed executable defaults such as Git LFS filters from entering this non-LFS route without changing the host configuration. Repository-local credentials remain available; all existing repository-local routing, filter, hook, checkout and identity guards remain enforced. No filter allowlist or guard bypass is added.

Pre-publication rejection reports only an explicit allowlisted reason and execution stage. Unknown exceptions retain the generic rejection reason. Arguments, exception text, Git diagnostics, credentials and private values are never copied into this diagnostic output. The existing post-push `UNCONFIRMED` boundary is unchanged; a diagnostic code is not permission to retry or publish.

## Bounded close-only baseline advancement

After acquiring the shared workflow writer lock and validating execution/origin identity, the CLI reads current Store main once and fetches that exact SHA without tags, submodules, a floating ref or force. `FETCH_HEAD` must equal the selected SHA. The initial checkout must be the clean reviewed anchor. No checkout advancement or candidate write happens until the fetched immutable history is validated.

Only a non-shallow linear descendant chain of at most 64 commits is accepted. Every adjacent commit is independently inspected across the entire repository, with at most 256 changed paths and 256 KiB of raw diff metadata per commit. Replacement objects are disabled; local graft files and inherited `GIT_GRAFT_FILE` overrides are rejected before ancestry inspection. Checking only the final net diff is insufficient: a forbidden change later reverted still fails.

Allowed changes are restricted to November 10, 2026:

- New `collector-state/2026-11/2026-11-10-close-<16 lowercase hex>-publication.json` or `close_retry` publication receipts.
- New `proofs/deterministic-metrics/2026-11/2026-11-10/close/<40 lowercase hex>/close-<valid HHMMSS>-et.json` proof blobs.
- Additions or updates to the exact `2026-11-10-close-missing.json` / `2026-11-10-close_retry-missing.json` collector-state files, deterministic close `latest.json`, and `collector-state/market-data-inventory.json`.

All paths above are under `data/market-data/`. Existing receipts/proof blobs cannot be rewritten. Deletions, renames, merges, symlinks, executable/type/mode changes, unknown paths, other dates and all GLD/history/source/attribute/accounting changes are rejected. In particular, every historical budget byte remains unchanged. Existing artifacts from the selected actual base are preserved; inventory is regenerated from that full base plus the six GLD additions.

Immutable pins retain both `approved_reviewed_store_sha` and actual `store_start_sha`. These identities and the fixed policy are recorded in report and append lineage. Preparation and independent final candidate verification revalidate the entire reviewed-to-actual chain from Git objects; staged provenance is never treated as authority. Main is resolved only once. The exact actual base is still checked immediately before the single push. Any later drift stops this execution, without resampling, rebuilding or retrying.

## Write and proof boundaries

One complete forward candidate may contain only:

1. GLD's existing open shard and index, with six new rows and truthful append lineage.
2. Inventory derived from the full current Store candidate.
3. A new request-specific reconciliation report under `collector-state/retained-daily-reconciliation/`.
4. Its separate output manifest in the same namespace.

All original records, sealed shards, prior baseline/lineage, original recovery archives and receipts, other assets, sessions and snapshots remain unchanged. Every budget file remains byte-identical: no old 67-credit ledger replaces the later 200-credit state, and the retained earlier debit is neither charged again nor refunded.

The immutable report initially says `CANDIDATE_VALIDATED` and requires a terminal receipt. Independently derived required output closure includes GLD's index and every shard, the inventory, and new report. The manifest is separate from accounting. Before publication, the implementation rechecks immutable history/additions/provenance and allowed changes, rather than trusting declared hashes alone.

Only one no-force fact push is allowed. Actual Store main must still equal the pinned parent under the shared writer group. Terminal `VERIFIED` is available only after the existing verifier reads exact main, fetches the immutable candidate, verifies object closure, creates or confirms its deterministic retention tag, and reads that tag back. This proves only this append-reconciliation publication, not completeness of the original batch or downstream research.

## Uncertain outcomes

Any attempted-push failure or incomplete publication proof returns an unconfirmed outcome with the candidate identity. The producer does not retry the fact push, write a second diagnostic commit, refund, reset or roll back. A retention failure can coexist with an advanced main; neither is hidden by reporting success. Inspect actual immutable objects and refs before deciding on any separately authorized follow-up.

## Verification and deployment boundary

Repository tests use synthetic values and temporary local bare Git remotes. Private provider rows must not enter this public Compute repository, test fixtures, logs or uploaded artifacts. Local test receipts are not production receipts. The source remains local until separately authorized publication; a source publication/merge and an actual Store dispatch are separate decisions.

### 只补昨收时的记录形状

同一保留回补入口支持两种严格形状：v1 保留四个价格，仍须两家独立来源。v2 仅供 SOXX 盘前昨收：一家已准入、许可有效的来源即可，若提交两家则仍须独立且同口径同价。记录、观察与授权原始导出都用 `schema_version: 2` 和 `close_decimal`，不接受 OHLC、成交量、净值或未核实的拆分口径。单源的持久化地址只记录准入清单上的 HTTPS origin，不记录请求路径或密钥。历史源、信任签名、锁、写入范围、同一逻辑去重和原子读回规则均不变。两种形状不可互相覆盖已有同日记录。仅解析到未复权昨收，不代表可作为已证明的拆分复权来源。
