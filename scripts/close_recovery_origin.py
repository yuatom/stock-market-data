"""Combine an original, dated Close run and exact retained gaps. No dispatch."""
from datetime import timedelta

from scripts import ordinary_eod_pre_origin as P

S = P.S
COLLECT_STEP = "Collect qualified facts into private Store checkout"


def _single_step(steps, name):
    matches = [step for step in steps if step["name"] == name]
    S.need(len(matches) == 1)
    return matches[0]


def resolve(run, control_sha, original_pin, *, now, read_control, read_coverage,
            request=P.H.request_github, require_pre_provider_stop=False):
    """Verify original control provenance; never infer an occurrence from cron.

    The caller supplies trusted API GitHub metadata and an exact Git object
    reader. The serialized result is advisory, not an execution grant.
    """
    try:
        S.need(S.oid(control_sha) and S.oid(original_pin) and now.utcoffset() is not None)
        proof, jobs = P._run_and_jobs(run, request)
        S.need(type(proof["workflow_id"]) is int and proof["workflow_id"] == P.CONTROL_WORKFLOW_ID
               and proof["name"] == P.CONTROL_WORKFLOW_NAME and proof["event"] == "push"
               and proof["path"] in (P.H.CALLER, P.H.CALLER + "@refs/heads/" + P.CONTROL_BRANCH)
               and proof["head_sha"] == control_sha and proof["head_branch"] == P.CONTROL_BRANCH
               and proof["status"] == "completed" and proof["conclusion"] in ("success", "failure"))
        for key in ("repository", "head_repository"):
            S.need(P._identity(proof[key], P.H.COMPUTE_ID, label_key="full_name", label=P.H.COMPUTE, fork=False))
        for key in ("actor", "triggering_actor"):
            S.need(P._identity(proof[key], P.OWNER_ID, label_key="login", label=P.OWNER_LOGIN))
        refs = [ref for ref in proof["referenced_workflows"] if ref["path"].split("@", 1)[0] == P.H.COMPUTE + "/" + P.H.CALLEE]
        S.need(len(refs) == 1 and refs[0]["sha"] == original_pin and refs[0]["ref"] == "refs/heads/main")
        created, began, updated = (P._utc_stamp(proof[key]) for key in ("created_at", "run_started_at", "updated_at"))
        S.need(created <= began <= updated <= now and now - created <= timedelta(hours=48))
        # This is the independently verified original push time, not the late wake.
        day = created.astimezone(P.H.WINDOW).date().isoformat()
        raw = read_control(control_sha, P.CONTROL_FILE)
        doc = P._verified_control(raw, day, original_pin, created, stage="close")
        candidates = [job for job in jobs if job["name"] == P.PRE_JOB]
        S.need(len(candidates) == 1)
        job = candidates[0]
        S.need(type(job["run_id"]) is int and job["run_id"] == int(run)
               and type(job["run_attempt"]) is int and job["run_attempt"] == 1 and job["head_sha"] == control_sha
               and job["status"] == "completed" and job["conclusion"] == proof["conclusion"])
        n, start, done = P._completed_step(job, P.RESOLVE_STEP)
        job_start, job_end = (P._utc_stamp(job[key]) for key in ("started_at", "completed_at"))
        S.need(began <= job_start <= start <= done <= job_end <= updated)
        collected = _single_step(job["steps"], COLLECT_STEP)
        S.need(collected["status"] == "completed" and type(collected["number"]) is int and n < collected["number"])
        if proof["conclusion"] == "success":
            c, collect_start, collect_end = P._completed_step(job, COLLECT_STEP)
            v, verify_start, verify_end = P._completed_step(job, P.H.VERIFY_STEP)
            S.need(n < c < v and done <= collect_start <= collect_end <= verify_start <= verify_end <= job_end)
            original = "completed_and_store_verified"
        elif collected["conclusion"] == "skipped":
            verify = _single_step(job["steps"], P.H.VERIFY_STEP)
            S.need(verify["status"] == "completed" and verify["conclusion"] == "skipped")
            original = "stopped_before_provider"
        else:
            original = "provider_attempted_or_unknown"
        if require_pre_provider_stop and original != "stopped_before_provider":
            return None
        from scripts.close_recovery_preflight import assess
        gap = assess(day, now, read_coverage)
        if original == "completed_and_store_verified":
            result = "already_complete" if gap["status"] == "nothing_missing" else "original_completed_no_automatic_retry"
        elif original == "provider_attempted_or_unknown":
            result = "original_provider_attempted_or_unknown"
        else:
            result = ("candidate_exact_gap_before_original_vendor" if gap["empty_symbols"] else gap["status"])
        return dict(trade_date=day, transaction_id=doc["transaction_id"], original_run_id=run,
                    control_sha=control_sha, control_blob_sha=S.blob(raw), original_status=original,
                    status=result, coverage=gap, dispatch_authorized=False)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError, IndexError):
        return None


def _exact_control(repo, sha, relative):
    import re
    from scripts.close_recovery_preflight import _git
    S.need(relative == P.CONTROL_FILE and S.oid(sha))
    S.need(_git(repo, "cat-file", "-t", sha).strip() == b"commit")
    entry = _git(repo, "ls-tree", "-z", sha, "--", relative)
    match = re.fullmatch(rb"100644 blob ([0-9a-f]{40})\t" + re.escape(relative.encode()) + rb"\x00", entry)
    S.need(match is not None)
    blob = match[1].decode()
    size = int(_git(repo, "cat-file", "-s", blob))
    S.need(0 < size <= 32768)
    raw = _git(repo, "cat-file", "blob", blob)
    S.need(len(raw) == size and S.blob(raw) == blob)
    return raw


def main(argv=None, *, request=P.H.request_github, now=None):
    import argparse
    import json
    import subprocess
    from datetime import datetime, timezone
    from pathlib import Path
    from scripts.close_recovery_preflight import _coverage_at

    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source-run", required=True)
    cli.add_argument("--control-sha", required=True)
    cli.add_argument("--original-compute-pin", required=True)
    cli.add_argument("--control-repo", required=True, type=Path)
    cli.add_argument("--store-repo", required=True, type=Path)
    cli.add_argument("--store-sha", required=True)
    args = cli.parse_args(argv)
    if not S.oid(args.store_sha):
        cli.error("an exact Store commit is required")
    try:
        outcome = resolve(args.source_run, args.control_sha, args.original_compute_pin,
            now=now or datetime.now(timezone.utc),
            read_control=lambda sha, path: _exact_control(args.control_repo.resolve(), sha, path),
            read_coverage=lambda day: _coverage_at(args.store_repo.resolve(), args.store_sha, day),
            request=request)
    except subprocess.SubprocessError:
        outcome = None
    if outcome is None:
        cli.exit(2, "original Close recovery evidence not established\n")
    print(json.dumps(outcome | {"store_sha": args.store_sha}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
