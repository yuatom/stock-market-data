"""Bounded transport for verified regular Close bytes, not a new data source."""
import hashlib
import json
import re
import tempfile
from datetime import date
from pathlib import Path

MAX_PART_BYTES = 64 * 1024
MAX_REFS = 256
MAX_PARTS = 32
# Only the existing native provider already retained by ordinary Close.
# Never transport another source without a separate retention decision.
NATIVE_PROVIDER = "twelve_data_basic"
MATCH_SHA = re.compile(r"[0-9a-f]{40}\Z")
MATCH_COMPONENT = re.compile(r"[A-Za-z0-9._-]+\Z")

class BundleError(ValueError):
    pass

def git_blob(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw).hexdigest()

def _json_bytes(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode("utf-8")

def _read_regular(root, relative, limit):
    parts = relative.split("/")
    if any(p in (".", "..") or not MATCH_COMPONENT.fullmatch(p) for p in parts):
        raise BundleError("unsafe path")
    path = root
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise BundleError("ref may not use a symlink")
    if not path.is_file():
        raise BundleError("exact source path missing")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise BundleError("source exceeds transport bound")
    return raw

def bundle(root, snapshot, trade_date):
    """Return files in memory; caller seals them in the existing Store publication."""
    root = Path(root).absolute()
    if date.fromisoformat(trade_date).isoformat() != trade_date:
        raise BundleError("invalid trade date")
    prefix = f"snapshots/{trade_date[:7]}/{trade_date}/close/"
    try:
        relative = Path(snapshot).absolute().relative_to(root).as_posix()
    except ValueError as exc:
        raise BundleError("snapshot outside store") from exc
    if not re.fullmatch(re.escape(prefix) + r"close-[0-9]{6}-et\.json",relative):
        raise BundleError("not a normal Close snapshot")
    root = root.resolve()
    raw = _read_regular(root, relative, 1024 * 1024)
    doc = json.loads(raw)
    if (not isinstance(doc,dict) or doc.get("stage") != "close"
            or doc.get("trade_date") != trade_date
            or doc.get("target_window") != {"start":"15:45","end":"16:00"}):
        raise BundleError("snapshot outside ordinary Close scope")
    refs = doc.get("data_refs")
    if not isinstance(refs,list) or not 1 <= len(refs) <= MAX_REFS:
        raise BundleError("invalid capture count")
    sha = git_blob(raw)
    out_prefix = f"collector-state/{trade_date[:7]}/{trade_date}-close-{sha}-capture-read-v1"
    capture_prefix = f"sessions/{trade_date[:7]}/{trade_date}/regular/"
    files, parts, seen, rows, size = {}, [], set(), [], 3

    def flush():
        nonlocal rows, size
        if len(parts) >= MAX_PARTS:
            raise BundleError("too many companion parts")
        name = out_prefix + f"/{len(parts)+1:03d}.json"
        body = b"[" + b",".join(rows) + b"]\n"
        files[name] = body
        parts.append({"path":name,"blob_sha":git_blob(body)})
        rows, size = [], 3

    for ref in refs:
        if not isinstance(ref,dict):
            raise BundleError("invalid capture ref")
        path, blob = ref.get("path"),ref.get("blob_sha")
        if (not isinstance(path,str) or not path.startswith(capture_prefix)
                or not re.fullmatch(re.escape(capture_prefix)
                                    + r"[0-9]{4}-[0-9]{4}/" + NATIVE_PROVIDER + r"/[A-Za-z0-9_-]+\.json",path)
                or ref.get("provider") != NATIVE_PROVIDER or path in seen
                or not isinstance(blob,str) or not MATCH_SHA.fullmatch(blob)):
            raise BundleError("invalid or duplicate capture ref")
        seen.add(path)
        data = _read_regular(root,path,MAX_PART_BYTES)
        if git_blob(data) != blob:
            raise BundleError("capture blob mismatch")
        encoded = _json_bytes({"path":path,"sha":blob,"body":data.decode("utf-8",errors="strict")})
        if len(encoded)+3 > MAX_PART_BYTES:
            raise BundleError("single capture exceeds packing bound")
        if size+len(encoded)+bool(rows)>MAX_PART_BYTES:
            flush()
        size += len(encoded)+bool(rows)
        rows.append(encoded)
    if rows:
        flush()
    locator = {"schema_version":1,"snapshot_path":relative,"snapshot_blob_sha":sha,
               "trade_date":trade_date,"stage":"close","parts":parts}
    return locator, files


def install(root, snapshot, trade_date):
    """Stage the whole companion in one new directory, publish index with parts."""
    locator, parts = bundle(root,snapshot,trade_date)
    directory = next(iter(parts)).rsplit("/",1)[0]
    index = directory + "/index.json"
    files = {**parts, index: _json_bytes(locator)+b"\n"}
    root = Path(root).resolve()
    target = root/directory
    for parent in (target, *target.parents):
        if parent == root:
            break
        if parent.is_symlink():
            raise BundleError("unsafe companion path")
    if target.exists():
        if not target.is_dir() or set(p.name for p in target.iterdir()) != {Path(p).name for p in files}:
            raise BundleError("immutable companion directory conflict")
        if any(_read_regular(root,name,MAX_PART_BYTES) != body for name,body in files.items()):
            raise BundleError("immutable companion byte conflict")
    else:
        target.parent.mkdir(parents=True,exist_ok=True)
        # Temporary data is not under data/market-data, so git add cannot include
        # an interrupted staging operation. Same repository volume for rename.
        with tempfile.TemporaryDirectory(prefix=".capture-read.",dir=root.parent.parent) as tmp:
            candidate=Path(tmp)/"companion"
            candidate.mkdir()
            for name, body in files.items():
                (candidate/Path(name).name).write_bytes(body)
            # The existing collector writer owns this checkout. A competing
            # publisher cannot replace a nonempty destination with rename.
            candidate.rename(target)
    return set(files)
