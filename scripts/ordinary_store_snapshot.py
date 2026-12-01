"""Separate the ordinary writer's CAS parent from its durable data snapshot."""
from dataclasses import dataclass
from scripts import retained_price_only_slots as S

ROOT = S.ROOT.rstrip("/")
MAX_CONTROL_COMMITS = 8

@dataclass(frozen=True)
class OrdinaryStoreSnapshot:
    store_base: str
    data_commit: str
    data_tree: str

def resolve_snapshot(store, base):
    """Read only an exact tagged market tree at the live first-parent tip.

    A code-only release can reuse a durable snapshot, not a missing or
    different one. The returned Store base is always the actual writer CAS
    parent, never the ancestor used for reading.
    """
    try:
        if not S.oid(base) or S.remote(store,S.MAIN)!=base:
            return None
        data_tree=S.val(store,'rev-parse','--verify',f'{base}:{ROOT}')
        if not S.oid(data_tree) or S.val(store,'cat-file','-t',data_tree)!='tree':
            return None
        admissible=[base]
        for _ in range(MAX_CONTROL_COMMITS):
            head=admissible[-1]
            line=S.val(store,'rev-list','--parents','-n1',head).split()
            if len(line)<2 or line[0]!=head or not S.oid(line[1]):
                break
            parent=line[1]
            probe=S.git(store,'rev-parse','--verify','--quiet',f'{parent}:{ROOT}',allow_fail=True)
            if probe.returncode or probe.stdout.decode('ascii').strip()!=data_tree:
                break
            raw=S.git(store,'diff-tree','--no-commit-id','-r','--no-renames','--name-only','-z',parent,head).stdout
            paths=raw.split(b'\0') if raw else [b'']
            if paths[-1]!=b'' or any(not p.startswith((b'.github/workflows/',b'docs/')) for p in paths[:-1]):
                break
            admissible.append(parent)
        requested=[S.TAG+commit for commit in admissible]
        rows=S.val(store,'ls-remote','--refs','origin',*requested)
        observed={}
        for row in rows.splitlines():
            oid, sep, ref=row.partition('\t')
            if not sep or ref not in requested or ref in observed or oid!=ref.removeprefix(S.TAG):
                return None
            observed[ref]=oid
        candidate=next((observed[ref] for ref in requested if ref in observed),None)
        if candidate is None or S.remote(store,S.MAIN)!=base:
            return None
        return OrdinaryStoreSnapshot(base,candidate,data_tree)
    except Exception:
        return None

def snapshot_is_current(store, snapshot):
    """Cheap recheck of the two independent references before each CAS."""
    return (snapshot is not None and S.remote(store,S.MAIN)==snapshot.store_base and
            S.remote(store,S.TAG+snapshot.data_commit)==snapshot.data_commit)

def classify_gap_states(states):
    values = tuple(states.values())
    if 'verified_exact_target_gap' in values:
        return 'needs_data'
    if values and all(v == 'native_already_qualified' for v in values):
        return 'already_qualified'
    return 'held'
