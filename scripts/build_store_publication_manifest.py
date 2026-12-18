#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any

DECLARED_PATH_KEYS = {"snapshot_path", "result_state_path", "probe_path"}


class PublicationManifestError(RuntimeError):
    pass


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise PublicationManifestError(
            f"git {' '.join(args)} failed ({result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def _git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()


def _last_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    for line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return {}


def _declared_paths(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key in DECLARED_PATH_KEYS and isinstance(item, str) and item:
                found.add(item)
            else:
                found.update(_declared_paths(item))
    elif isinstance(value, list):
        for item in value:
            found.update(_declared_paths(item))
    return found


def _verified_optional_price_locator(
    store_root: Path, trade_date: str, actual: set[str], candidates: Any
) -> dict[str, str]:
    """Keep exact same-publication paths only; never expand acquisition or scope."""
    if type(candidates) is not dict or len(candidates) > 200:
        return {}
    syntax = re.compile(rf"collector-state/{re.escape(trade_date[:7])}/price-only-[0-9a-f]{{64}}\.json")
    valid = {}
    for symbol, path in candidates.items():
        if (type(symbol) is not str or not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", symbol)
                or not isinstance(path, str) or not syntax.fullmatch(path) or path not in actual):
            continue
        source = store_root / path
        try:
            if not source.is_file() or any(p.is_symlink() for p in (source,*source.parents)
                    if p == store_root or store_root in p.parents):
                continue
            if not 0 < source.stat().st_size <= 4_000_000:
                continue
            raw = source.read_bytes()
            packet = json.loads(raw)
        except (OSError, ValueError, RecursionError):
            # Even a bounded-size JSON packet may exceed decoder limits.
            # That invalidates the optional locator, not healthy EOD outputs.
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if (isinstance(packet, dict) and packet.get("kind") == "normalized_daily_price_only_evidence"
                and packet.get("symbol") == symbol and packet.get("execution_day") == trade_date
                and path.endswith(f"/price-only-{digest}.json")):
            valid[symbol] = path
    return valid


def _verify_retained_close_receipt(
    repo: Path, store: Path, manifest: Path, request: str, day: str
) -> None:
    """Prove any existing receipt against its producer, not today's inventory."""
    try:
        from scripts.verify_store_publication import StorePublicationError, _verify_required_manifest
    except ModuleNotFoundError:
        from verify_store_publication import StorePublicationError, _verify_required_manifest

    def require(ok: bool) -> None:
        if not ok:
            raise PublicationManifestError("existing Close publication receipt is not verified")

    def plain_path(path: Path) -> bool:
        return not any(part.is_symlink() for part in (path, *path.parents)
                       if part == store or store in part.parents)

    def entries(pin: str, paths: list[str]) -> dict[str, str]:
        rows = _git(repo, "--literal-pathspecs", "ls-tree", "-r", pin, "--", *paths)
        found = {}
        for row in rows.splitlines():
            match = re.fullmatch(r"100644 blob ([0-9a-f]{40})\t([A-Za-z0-9._/-]+)", row)
            require(match is not None)
            found[match[2]] = match[1]
        require(set(found) == set(paths))
        return found

    def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result

    require(plain_path(manifest))
    rel = manifest.relative_to(repo).as_posix()
    try:
        if not manifest.exists():
            # A missing checkout file is not the same as no published receipt.
            require(not _git(repo, "--literal-pathspecs", "ls-tree", "HEAD", "--", rel).strip())
            return
        require(manifest.is_file())
        blob = entries("HEAD", [rel])[rel]
        require(0 < manifest.stat().st_size < 8 * 1024 * 1024)
        raw = manifest.read_bytes()
        require(_git_blob_sha(raw) == blob)
        prior = json.loads(_git(repo, "cat-file", "blob", blob), object_pairs_hook=unique_keys)
        require(type(prior) is dict and set(prior) ==
                {"schema_version", "request_id", "trade_date", "stage", "required_outputs"}
                and type(prior["schema_version"]) is int and prior["schema_version"] == 1
                and prior["request_id"] == request and prior["trade_date"] == day
                and prior["stage"] == "close")
        refs = prior["required_outputs"]
        require(type(refs) is list and 0 < len(refs) <= 320)
        # Reject ambiguous Git paths before passing them to the common verifier.
        for row in refs:
            require(type(row) is dict and type(row.get("path")) is str
                    and re.fullmatch(r"[A-Za-z0-9._/-]+", row["path"]) is not None
                    and all(part not in ("", ".", "..") for part in row["path"].split("/")))
        producer = _git(repo, "log", "--first-parent", "-n", "2", "--diff-filter=A",
                        "--format=%H", "HEAD", "--", rel).splitlines()
        require(len(producer) == 1 and re.fullmatch(r"[0-9a-f]{40}", producer[0]) is not None)
        require(entries(producer[0], [rel])[rel] == blob)
        verified = _verify_required_manifest(repo, producer[0], rel)
        require(entries(producer[0], [row["path"] for row in verified]) ==
                {row["path"]: row["blob_sha"] for row in verified})
        pattern = re.compile(rf"snapshots/{re.escape(day[:7])}/{re.escape(day)}/close/close-[0-9]{{6}}-et\.json")
        for row in refs:
            if pattern.fullmatch(row["path"]):
                snapshot = store / row["path"]
                full_path = snapshot.relative_to(repo).as_posix()
                require(plain_path(snapshot) and snapshot.is_file()
                        and entries("HEAD", [full_path])[full_path] == row["blob_sha"]
                        and _git_blob_sha(snapshot.read_bytes()) == row["blob_sha"])
                return
        raise PublicationManifestError("existing Close publication receipt has no dated snapshot")
    except (OSError, ValueError, RecursionError, StorePublicationError, PublicationManifestError):
        raise PublicationManifestError("existing Close publication receipt is not verified") from None


def build_manifest(
    *,
    store_root: Path,
    result_file: Path,
    request_id: str,
    trade_date: str,
    stage: str,
) -> Path | None:
    store_root = store_root.resolve()
    repo_root = Path(_git(store_root, "rev-parse", "--show-toplevel").strip()).resolve()
    data_root = repo_root / "data" / "market-data"
    if store_root != data_root:
        raise PublicationManifestError("store_root must equal repository data/market-data root")

    result = _last_json(result_file)
    eod_diagnostic: tuple[str, dict[str, Any]] | None = None
    if stage == "previous_session_eod" and not result.get("result_state_path"):
        raise PublicationManifestError("ordinary EOD result is missing required private diagnostic output")
    if stage == "previous_session_eod":
        relative = result["result_state_path"]
        path_pattern = (
            rf"collector-state/{re.escape(trade_date[:7])}/"
            rf"{re.escape(trade_date)}-previous_session_eod-[0-9a-f]{{16}}-conflicts\.json"
        )
        if not isinstance(relative, str) or not re.fullmatch(path_pattern, relative):
            raise PublicationManifestError("ordinary EOD diagnostic path is invalid")
        diagnostic_path = store_root / relative
        try:
            diagnostic = json.loads(diagnostic_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PublicationManifestError("ordinary EOD diagnostic is missing or invalid JSON") from exc
        if not isinstance(diagnostic, dict):
            raise PublicationManifestError("ordinary EOD diagnostic is missing required evidence")
        invocation = diagnostic.get("invocation") if isinstance(diagnostic, dict) else None
        conflicts = diagnostic.get("conflicts") if isinstance(diagnostic, dict) else None
        counts_valid = (
            isinstance(diagnostic, dict)
            and isinstance(diagnostic.get("failure_target_count"), int)
            and isinstance(diagnostic.get("conflict_record_count"), int)
            and isinstance(diagnostic.get("conflict_diagnostic_record_count"), int)
            and isinstance(conflicts, list)
            and diagnostic["conflict_diagnostic_record_count"] == len(conflicts)
            and diagnostic["conflict_record_count"] >= len(conflicts)
            and diagnostic.get("conflict_diagnostics_truncated")
                == (diagnostic["conflict_record_count"] > len(conflicts))
        )
        identity_valid = (
            isinstance(invocation, dict)
            and invocation.get("mode") == "previous_session_eod"
            and isinstance(invocation.get("invocation_id"), str)
            and bool(invocation["invocation_id"])
            and all(re.fullmatch(r"[0-9a-f]{40}", str(diagnostic.get(key) or ""))
                    for key in ("compute_sha", "store_input_sha"))
        )
        if (diagnostic.get("schema_version") != 1
                or diagnostic.get("diagnostic_authority") != "non_authoritative_conflict_evidence"
                or diagnostic.get("trade_date") != trade_date
                or not counts_valid or not identity_valid):
            raise PublicationManifestError("ordinary EOD diagnostic is missing required evidence")
        expected_token = hashlib.sha256(invocation["invocation_id"].encode("utf-8")).hexdigest()[:16]
        if not relative.endswith(f"{expected_token}-conflicts.json"):
            raise PublicationManifestError("ordinary EOD diagnostic path does not match invocation identity")
        eod_diagnostic = (relative, diagnostic)
    declared: set[str] = set()
    for path in _declared_paths(result):
        if path.startswith("data/market-data/"):
            path = path[len("data/market-data/") :]
        candidate = store_root / path
        if not candidate.is_file():
            raise PublicationManifestError(f"producer declared output does not exist: {path}")
        declared.add(path)

    if stage == "close" and result.get("snapshot_written") is True:
        # A transport-only companion. Any lack of batch support must not
        # discard a valid collection or broaden the selected snapshot.
        try:
            from scripts.close_capture_read_bundle import install as install_close_capture_bundle
        except ModuleNotFoundError:
            from close_capture_read_bundle import install as install_close_capture_bundle
        selected = result.get("snapshot_path")
        if isinstance(selected, str):
            if selected.startswith("data/market-data/"):
                selected = selected[len("data/market-data/"):]
            try:
                declared.update(install_close_capture_bundle(store_root, store_root / selected, trade_date))
            except (OSError, ValueError, RecursionError):
                pass

    changed = _git(
        repo_root,
        "ls-files",
        "--modified",
        "--others",
        "--exclude-standard",
        "--",
        "data/market-data",
    )
    actual: set[str] = set()
    for full in changed.splitlines():
        full = full.strip()
        if not full or not full.startswith("data/market-data/"):
            continue
        relative = full[len("data/market-data/") :]
        candidate = store_root / relative
        if candidate.is_file():
            actual.add(relative)

    if eod_diagnostic is not None:
        relative, diagnostic = eod_diagnostic
        # Optional discovery must never stop publication of valid ordinary rows.
        # Restrict cleanup to the diagnostic written by this invocation; never
        # rewrite an unchanged prior diagnostic merely to add a locator status.
        if relative in actual and "retained_price_packet_candidates" in diagnostic:
            candidates = diagnostic["retained_price_packet_candidates"]
            valid = _verified_optional_price_locator(store_root, trade_date, actual, candidates)
            if type(candidates) is not dict or candidates != valid:
                diagnostic.pop("retained_price_packet_candidates")
                if valid:
                    diagnostic["retained_price_packet_candidates"] = valid
                diagnostic["retained_price_packet_locator_status"] = "partial_or_unavailable"
                (store_root / relative).write_text(
                    json.dumps(diagnostic, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                )
    outputs = sorted(actual | declared)
    stable_request_id = request_id.strip() or f"scheduled-{trade_date}-{stage}"
    token = hashlib.sha256(stable_request_id.encode("utf-8")).hexdigest()[:16]
    manifest = (
        store_root
        / "collector-state"
        / trade_date[:7]
        / f"{trade_date}-{stage}-{token}-publication.json"
    )
    if (
        stage == "close"
        and stable_request_id == f"scheduled-{trade_date}-close"
        and set(outputs) <= {"collector-state/market-data-inventory.json",
                             manifest.relative_to(store_root).as_posix()}
        and result.get("mode") == "close"
        and result.get("status") == "close_symbols_already_fenced"
        and result.get("snapshot_written") is False
        and type(result.get("close_symbol_granted_count")) is int
        and result["close_symbol_granted_count"] == 0
    ):
        # Inventory is still committed by the caller, but a fenced no-op
        # neither publishes a snapshot nor creates/replaces its receipt.
        _verify_retained_close_receipt(repo_root, store_root, manifest, stable_request_id, trade_date)
        return None
    if not outputs:
        return None

    refs = []
    for relative in outputs:
        raw = (store_root / relative).read_bytes()
        refs.append({"path": relative, "blob_sha": _git_blob_sha(raw)})

    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "request_id": stable_request_id,
                "trade_date": trade_date,
                "stage": stage,
                "required_outputs": refs,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--store-root", required=True)
    parser.add_argument("--result-file", required=True)
    parser.add_argument("--request-id", default="")
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--stage", required=True)
    args = parser.parse_args()
    manifest = build_manifest(
        store_root=Path(args.store_root),
        result_file=Path(args.result_file),
        request_id=args.request_id,
        trade_date=args.trade_date,
        stage=args.stage,
    )
    if manifest is None:
        print("")
    else:
        print(manifest.relative_to(Path(args.store_root).resolve()).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

