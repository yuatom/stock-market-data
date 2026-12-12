"""Fetch original retained native evidence, without executing historical code."""
import re
from subprocess import TimeoutExpired

from scripts import ordinary_eod_pre_origin as old
from scripts import private_writer_single_request as claims
from scripts import retained_daily_suffix_authority as A
from scripts import retained_daily_suffix_origin as O
from scripts import retained_price_only_dispatch as transport
from scripts import retained_price_only_slots as S


TRANSIENT_GIT_READ = (b'tls handshake timeout', b'connection reset', b'connection timed out',
                      b'operation timed out', b'early eof', b'unexpected eof',
                      b'empty reply from server', b'remote end hung up unexpectedly',
                      b'returned error: 502', b'returned error: 503', b'returned error: 504')


def read_ref(repo, ref, *, run=S.git):
    """Re-read a literal ref once only after explicit transient transport loss."""
    A.need(isinstance(ref,str) and re.fullmatch(r'refs/(heads|tags)/[A-Za-z0-9._/-]+',ref)
           and all(x not in ('', '.', '..') for x in ref.split('/')))
    for attempt in range(2):
        try:
            out=run(repo,'ls-remote','--refs','origin',ref,allow_fail=True)
        except TimeoutExpired:
            if attempt==0:
                continue
            raise O.Hold('retained Git read unavailable') from None
        if out.returncode==0:
            raw=out.stdout.decode('ascii').strip()
            if not raw:
                return None
            oid,sep,key=raw.partition('\t')
            A.need(bool(sep) and key==ref and S.oid(oid))
            return oid
        if attempt==0 and any(x in out.stderr.lower() for x in TRANSIENT_GIT_READ):
            continue
        raise O.Hold('retained Git read unavailable')
    raise O.Hold('retained Git read unavailable')


def get_metadata(method,path,*,request=old.H.request_github):
    A.need(method=='GET')
    for attempt in range(2):
        try:
            status,raw=request(method,path)
        except (TimeoutError,ConnectionError):
            if attempt==0:
                continue
            raise O.Hold('retained run metadata unavailable') from None
        if attempt==0 and status in (500,502,503,504):
            continue
        return status,raw
    raise O.Hold('retained run metadata unavailable')


def exact_commit(repo, commit, *, fetch=transport._fetch):
    A.need(S.oid(commit))
    if S.git(repo, 'cat-file', '-e', commit+'^{commit}', allow_fail=True).returncode:
        fetch(repo, commit)
    A.need(S.val(repo, 'cat-file', '-t', commit)=='commit')
    line=S.val(repo,'rev-list','--parents','-n1',commit).split()
    A.need(bool(line) and line[0]==commit and all(S.oid(x) for x in line[1:]))
    return line[1:]


def tree_leaf(repo, commit, path):
    A.need(S.oid(commit) and O.literal(path))
    raw=S.git(repo,'ls-tree','-z',commit,'--',path).stdout
    a=raw.split(b'\0')
    A.need(len(a)==2 and not a[1])
    key,leaf=a[0].decode('ascii').split('\t')
    mode, kind, oid=key.split()
    A.need(leaf==path and mode=='100644' and kind=='blob' and S.oid(oid))
    return oid


def read_blob(repo, commit, path):
    oid=tree_leaf(repo,commit,path)
    raw=S.read(repo,commit,path)
    A.need(type(raw) is bytes and 0 < len(raw) <= 1024*1024 and S.blob(raw)==oid)
    return dict(path=path,sha=oid,body=raw.decode('utf-8'))


def changes(repo, base, commit):
    A.need(S.oid(base) and S.oid(commit))
    raw=S.git(repo,'diff-tree','--no-commit-id','--no-abbrev','-r','--no-renames','--raw','-z',base,commit).stdout
    A.need(0<len(raw)<=65536 and raw.endswith(b'\0'))
    items=raw[:-1].split(b'\0')
    A.need(len(items)%2==0 and 0<len(items)<=322)
    out=[]
    for record,path in zip(items[::2],items[1::2]):
        a=re.fullmatch(rb':(000000|100644) 100644 [0-9a-f]{40} ([0-9a-f]{40}) ([AM])',record)
        A.need(a is not None and (a[1]==b'000000')==(a[3]==b'A'))
        path=path.decode('ascii')
        A.need(O.literal(path) and path.startswith(S.ROOT))
        out.append(dict(filename=path,sha=a[2].decode(),status='added' if a[3]==b'A' else 'modified'))
    return out


def hydrate(compute_repo, store_repo, scope, *, request=get_metadata):
    """Read exact source and Store refs. Caller must verify both repo identities."""
    source,sibling=str(scope['source_run']),str(scope['sibling_run'])
    old_run,old_jobs=old._run_and_jobs(source,request)
    sibling_run,sibling_jobs=old._run_and_jobs(sibling,request)
    ctrl,pin,day=scope['origin_control'],scope['private_store'],scope['accounting_day']
    exact_commit(compute_repo,ctrl)
    control=read_blob(compute_repo,ctrl,old.CONTROL_FILE)
    tag_ref=S.TAG+pin
    A.need(read_ref(store_repo,tag_ref)==pin)
    parents=exact_commit(store_repo,pin)
    A.need(len(parents)==1)
    prefix=S.ROOT+f'collector-state/{day[:7]}/{day}-previous_session_eod-'
    request_id=f'ordinary-pre-catchup-{day}-{source}'
    diagnostic=read_blob(store_repo,pin,prefix+S.sha((sibling+'-1').encode())[:16]+'-conflicts.json')
    manifest=read_blob(store_repo,pin,prefix+S.sha(request_id.encode())[:16]+'-publication.json')
    ref=claims._request_ref(claims._ORDINARY_ROUTE,day,'previous-session',frozenset({claims._ORDINARY_ROUTE}))
    claim=read_ref(store_repo,ref)
    A.need(S.oid(claim) and exact_commit(store_repo,claim)==[])
    claim_payload=read_blob(store_repo,claim,'request.json')
    A.need(S.git(store_repo,'ls-tree','-r','--name-only','-z',claim).stdout==b'request.json\0')
    A.need(read_ref(store_repo,ref)==claim and read_ref(store_repo,tag_ref)==pin)
    def ref_shape(name,oid):
        return dict(ref=name,object=dict(type='commit',sha=oid))
    evidence=dict(origin=old_run,sibling=sibling_run,control=control,tag=ref_shape(tag_ref,pin),
        commit=dict(sha=pin,parents=parents,files=changes(store_repo,parents[0],pin)),
        diagnostic=diagnostic,manifest=manifest)
    receipt=dict(origin_run=old_run,sibling_run=sibling_run,origin_jobs=old_jobs,sibling_jobs=sibling_jobs,
        claim_ref=ref_shape(ref,claim),claim_ancestry=dict(parents=[],tree=[['request.json','100644',claim_payload['sha']]]),
        claim_payload=claim_payload)
    return evidence,receipt
