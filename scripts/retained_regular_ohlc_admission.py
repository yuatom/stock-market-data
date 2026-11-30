"""Held historical supplement adapter. No workflow, provider or CLI entry.

No owner key is enrolled by this change. Staging and legacy scalar signatures
are not publication approvals. Future wiring must use the existing trusted
private Store writer, its exact destination, and its single-attempt guard.
"""
import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
import re

from scripts import ordinary_retained_hosted_jobs as host_keys
from scripts import retained_price_only_slots as S
from scripts import retained_regular_ohlc_storage as G
from scripts.retained_price_only_dispatch import SOURCE_PREFIX as ARCHIVE_PREFIX
from scripts.retained_price_only_source_trust import SPKI

TRUST = "config/retained-regular-ohlc-owner-trust.json"
TRUST_KIND = "historical_regular_ohlc_owner_trust"
PERMIT = "reconciliation-authority/historical-regular-ohlc-permit.json"
SIG = "reconciliation-authority/historical-regular-ohlc-permit.ed25519"
PERMIT_KIND = "historical_regular_ohlc_single_symbol_permit"
RECORD_KIND = "retained_regular_ohlc_historical_supplement"
CLAIM_KIND = "retained_regular_ohlc_historical_slot_claim"
USE = "historical_research_only_no_cutoff_claim"
DOMAIN = b"RETAINED-HISTORICAL-REGULAR-OHLC-OWNER-V1\0"
CLAIM_PREFIX = "refs/heads/reconciliation-historical-regular-ohlc-slots/v1/"
TRANSITION_KIND = "retained_store_controls_only_v1"
CONTROL_PATHS = frozenset({".github/workflows/ordinary-retained-close.yml",
                           "config/eodhd-ordinary-iwm-private-use.md"})


class AdmissionHold(ValueError):
    pass


@dataclass(frozen=True)
class Approval:
    commit: str
    payload_blob: str
    signature_blob: str


@dataclass(frozen=True)
class Prepared:
    base: str
    commit: str
    manifest: str
    files: dict
    claim_ref: str
    claim_commit: str
    claim_raw: bytes
    valid_from: datetime
    expires: datetime
    tagged_input: str


@dataclass(frozen=True)
class Published:
    status: str
    commit: str
    manifest: str


def record_path(symbol):
    S.need(type(symbol) is str and symbol in G.MICS)
    return S.ROOT + f"recovery/supplemental/regular-ohlc/v1/{G.MICS[symbol]}/{symbol}/regular/{G.DAY}.json"


def permit_evidence_path(symbol):
    return record_path(symbol).removesuffix(".json")+"/owner-permit.json"


def _object(repo, commit, path, blob, max_bytes):
    S.need(S.oid(commit) and S.oid(blob) and S.val(repo,"cat-file","-t",commit)=="commit")
    raw=S.read(repo,commit,path)
    S.need(type(raw) is bytes and 0<len(raw)<=max_bytes and S.blob(raw)==blob)
    return raw


def _transition_pins(base,transition):
    S.need(S.oid(base) and type(transition) is dict and
           set(transition)=={"kind","tagged_first_parent","control_blobs"} and
           transition["kind"]==TRANSITION_KIND)
    parent,blobs=transition["tagged_first_parent"],transition["control_blobs"]
    S.need(S.oid(parent) and parent!=base and type(blobs) is dict and set(blobs)==CONTROL_PATHS and
           all(S.oid(oid) for oid in blobs.values()))
    return parent,blobs


def _control_history(store,base,transition):
    parent,blobs=_transition_pins(base,transition)
    S.need(S.val(store,"cat-file","-t",base)=="commit" and S.val(store,"cat-file","-t",parent)=="commit")
    graph=S.val(store,"rev-list","--parents","-n1",base).split()
    S.need(len(graph)==3 and graph[:2]==[base,parent] and S.oid(graph[2]))
    side=graph[2]
    S.need(side not in (base,parent) and S.val(store,"rev-list","--parents","-n1",side).split()==[side,parent] and
           S.val(store,"rev-parse",base+"^{tree}")==S.val(store,"rev-parse",side+"^{tree}"))
    delta=S.git(store,"diff-tree","--no-commit-id","--name-status","--no-renames","-r","-z",parent,base).stdout.split(b"\0")
    S.need(len(delta)==5 and delta[-1]==b"" and dict(zip(delta[1::2],delta[::2]))==
           {p.encode("ascii"):b"A" for p in CONTROL_PATHS})
    for path,oid in blobs.items():
        raw=S.read(store,base,path)  # exact regular 100644 Git blob, not a symlink or a submodule
        S.need(type(raw) is bytes and len(raw)>0 and S.blob(raw)==oid)
    return parent


def _origin_refs(store,base,tagged_input):
    return (S.remote(store,S.TAG+tagged_input)==tagged_input and
            (base==tagged_input or S.remote(store,S.TAG+base) is None) and S.remote(store,S.MAIN)==base)


def require_store_origin(store,base,transition=None):
    # Only this historical lane recognizes this exact previously reviewed control
    # merge shape, and still uses raw main as the native expected-old CAS input.
    anchor=base if transition is None else _control_history(store,base,transition)
    S.need(S.oid(anchor) and _origin_refs(store,base,anchor))
    return anchor


def _scope(store, *, compute_sha, expected_store_sha, staging_base, staging_commit, symbol, source, approval,
           source_archive_ref,store_transition=None):
    record_path(symbol)
    S.need(all(S.oid(x) for x in (compute_sha,expected_store_sha,staging_base,staging_commit)) and
           type(source) is G.Source and type(approval) is Approval and all(S.oid(x) for x in
           (approval.commit,approval.payload_blob,approval.signature_blob)) and
           type(source_archive_ref) is str and re.fullmatch(re.escape(ARCHIVE_PREFIX)+r"[0-9a-f]{64}",source_archive_ref))
    rows,files,_=G._rows_and_files(store,{symbol:source},symbol=symbol)
    row=rows[0]
    S.need(row["production_eligible"] is False and row["first_known"]==dict(status="unverified",at=None,evidence_ref=None))
    identity={k:row[k] for k in ("symbol","mic","asset_class","currency","session","trade_date","basis")}
    expected=dict(schema_version=1,kind=PERMIT_KIND,symbol=symbol,trade_date=G.DAY,use=USE,
        compute_sha=compute_sha,expected_store_sha=expected_store_sha,staging_base=staging_base,
        staging_commit=staging_commit,staging_manifest_blob=S.blob(files[G.symbol_manifest_path(symbol)]),
        source_commit=source.commit,raw_blob=source.raw_blob,source_proof_blob=source.proof_blob,
        source_archive_ref=source_archive_ref)
    if store_transition is not None:
        _control_history(store,expected_store_sha,store_transition)
        expected["store_transition"]=store_transition
    return row,identity,expected


def load_owner_policy(compute,pin,*,require_head):
    S.need(S.val(compute,"cat-file","-t",pin)=="commit")
    if require_head:
        S.need(S.val(compute,"rev-parse","HEAD")==pin)
    trust_raw=S.read(compute,pin,TRUST)
    S.need(type(trust_raw) is bytes and 0<len(trust_raw)<=4096)
    trust=S.parse(trust_raw)
    S.need(set(trust)=={"schema_version","kind","issuer","public_key_der"} and
           type(trust["schema_version"]) is int and trust["schema_version"]==1 and trust["kind"]==TRUST_KIND and
           type(trust["issuer"]) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,63}",trust["issuer"]))
    key=base64.b64decode(trust["public_key_der"],validate=True)
    S.need(len(key)==44 and key.startswith(SPKI) and base64.b64encode(key).decode("ascii")==trust["public_key_der"])
    return trust


def _verify_signature(compute,pin,expected,approval,raw,signature,*,now=None):
    # Completed inspection uses the original guarded release; no new grant.
    trust=load_owner_policy(compute,pin,require_head=now is not None)
    S.need(0<len(raw)<=16000 and len(signature)==64 and S.blob(raw)==approval.payload_blob and
           S.blob(signature)==approval.signature_blob)
    doc=S.parse(raw)
    S.need(type(doc) is dict and set(doc)==set(expected)|{"not_before","expires_at","issuer"} and
           type(doc["schema_version"]) is int and all(doc[k]==v for k,v in expected.items()) and
           doc["issuer"]==trust["issuer"])
    start,end=S.stamp(doc["not_before"]),S.stamp(doc["expires_at"])
    S.need(start<end<=start+timedelta(hours=1) and (now is None or start<=now<end))
    host_keys.verify_bundle(trust["public_key_der"],DOMAIN+raw,signature)
    return start,end


def _bundle(row,identity,expected,approval,raw,signature):
    symbol=identity["symbol"]
    path=record_path(symbol)
    permit_path=permit_evidence_path(symbol)
    approval_ids=dict(commit=approval.commit,blob=approval.payload_blob,signature_blob=approval.signature_blob)
    record=S.encode(identity|dict(schema_version=1,kind=RECORD_KIND,use=USE,scheduled_close_et=row["scheduled_close_et"],
        ohlc=row["ohlc"],first_known=row["first_known"],official_close=False,source=row["source"]|{
        "proof_blob":expected["source_proof_blob"],"archive_ref":expected["source_archive_ref"]},approval=approval_ids))
    evidence=S.encode(dict(schema_version=1,kind="historical_regular_ohlc_archived_owner_permit",approval=approval_ids,
        signed_payload=base64.b64encode(raw).decode("ascii"),signature=base64.b64encode(signature).decode("ascii")))
    manifest=S.ROOT+f"collector-state/retained-regular-ohlc-admission-{symbol}-{G.DAY}.json"
    scope=S.sha(b"retained-regular-ohlc-historical-slot/v1\0"+S.encode(identity))
    files={path:record,permit_path:evidence}
    files[manifest]=S.encode(dict(schema_version=1,stage=RECORD_KIND,trade_date=G.DAY,
        request_id="retained-ohlc-admission-"+scope[:32],required_outputs=[
            dict(path=p.removeprefix(S.ROOT),blob_sha=S.blob(data)) for p,data in sorted(files.items())]))
    return files,manifest,CLAIM_PREFIX+scope


def _claim(identity,market,parent,manifest,files,approval):
    symbol=identity["symbol"]
    return S.encode(identity|dict(schema_version=1,kind=CLAIM_KIND,market_commit=market,market_parent=parent,
        manifest=manifest,record_blob=S.blob(files[record_path(symbol)]),
        permit_evidence_blob=S.blob(files[permit_evidence_path(symbol)]),
        approval=dict(commit=approval.commit,blob=approval.payload_blob,signature_blob=approval.signature_blob)))


def prepare(store,compute,*,now,**inputs):
    """Verify and prepare local objects only. No refs, tags or transport."""
    try:
        row,identity,expected=_scope(store,**inputs)
        pin,base,symbol=(inputs[k] for k in ("compute_sha","expected_store_sha","symbol"))
        approval=inputs["approval"]
        S.need(S.val(store,"cat-file","-t",base)=="commit")
        staged=G.readback_symbol(store,inputs["staging_base"],inputs["staging_commit"],symbol,inputs["source"])
        S.need(staged==row)
        raw=_object(store,approval.commit,PERMIT,approval.payload_blob,16000)
        signature=_object(store,approval.commit,SIG,approval.signature_blob,64)
        start,expiry=_verify_signature(compute,pin,expected,approval,raw,signature,now=now)
        files,manifest,claim_ref=_bundle(row,identity,expected,approval,raw,signature)
        S.need(all(S.read(store,base,path) is None for path in files))
        market=S._commit(store,base,files)
        S._candidate(store,base,market,files,manifest)
        claim=_claim(identity,market,base,manifest,files,approval)
        claim_commit=S._commit(store,None,{"claim.json":claim})
        S.need(S.read(store,claim_commit,"claim.json")==claim)
        return Prepared(base,market,manifest,files,claim_ref,claim_commit,claim,start,expiry,
                        expected.get("store_transition",{}).get("tagged_first_parent",base))
    except Exception:
        raise AdmissionHold("historical regular OHLC exact admission refused") from None


def verify_completed(store,compute,*,owner_guard,**inputs):
    """Verify a prior publication without the staging/approval commit or fresh permit.

    Objects must already be available from the authenticated private Store and
    original approved Compute release. Missing proof, origin drift and partial
    acknowledgement HOLD; this function never publishes or retries anything.
    """
    try:
        S.need(owner_guard() is True)
        row,identity,expected=_scope(store,**inputs)
        pin,base,symbol=(inputs[k] for k in ("compute_sha","expected_store_sha","symbol"))
        approval=inputs["approval"]
        head=S.remote(store,S.MAIN)
        S.need(S.oid(head) and S.remote(store,S.TAG+head)==head)
        if "store_transition" in expected:
            original=expected["store_transition"]["tagged_first_parent"]
            S.need(S.remote(store,S.TAG+original)==original)
        archive=expected["source_archive_ref"]
        S.need(S.remote(store,archive)==expected["source_commit"])
        scope=S.sha(b"retained-regular-ohlc-historical-slot/v1\0"+S.encode(identity))
        ref=CLAIM_PREFIX+scope
        claimed=S.remote(store,ref)
        S.need(S.oid(claimed) and S.val(store,"rev-list","--parents","-n1",claimed)==claimed and
               S.val(store,"ls-tree","-r","--name-only",claimed)=="claim.json")
        claim_raw=S.read(store,claimed,"claim.json")
        claim=S.parse(claim_raw)
        market=claim["market_commit"]
        S.need(S.oid(market) and S.remote(store,S.TAG+market)==market and
               S.val(store,"merge-base",market,head)==market)
        sealed=_object(store,market,permit_evidence_path(symbol),claim["permit_evidence_blob"],24000)
        evidence=S.parse(sealed)
        raw=base64.b64decode(evidence["signed_payload"],validate=True)
        signature=base64.b64decode(evidence["signature"],validate=True)
        _verify_signature(compute,pin,expected,approval,raw,signature)
        files,manifest,claim_ref=_bundle(row,identity,expected,approval,raw,signature)
        S.need(claim_ref==ref and claim_raw==_claim(identity,market,base,manifest,files,approval))
        S._candidate(store,base,market,files,manifest)
        S.need(all(S.read(store,head,path)==data for path,data in files.items())
               and owner_guard() is True and S.remote(store,archive)==expected["source_commit"]
               and S.remote(store,ref)==claimed and S.remote(store,S.TAG+market)==market
               and S.remote(store,S.TAG+head)==head and S.remote(store,S.MAIN)==head)
        return Published("already_published",market,manifest)
    except Exception:
        raise AdmissionHold("historical regular OHLC durable readback unverified; do not retry") from None


def publish(store,compute,*,owner_guard,clock,readback_only=True,**inputs):
    """Unwired adapter for the existing single-writer role, not a new entrypoint.

    Only a newly admitted, never-attempted owner invocation may take the write
    path. The default readback-only mode covers all repeats or uncertain
    submissions and cannot
    reach transport. Once a native push begins it is never repeated here.
    """
    if readback_only:
        return verify_completed(store,compute,owner_guard=owner_guard,**inputs)
    try:
        S.need(owner_guard() is True)
        p=prepare(store,compute,now=clock(),**inputs)
        archive=inputs["source_archive_ref"]
        expected_source=inputs["source"].commit

        return _publish_prepared(store,p,owner_guard=owner_guard,clock=clock,archive=archive,
                                 expected_source=expected_source)
    except Exception:
        raise AdmissionHold("historical regular OHLC publication stopped; inspect without retry") from None



def _publish_prepared(store,p,*,owner_guard,clock,archive,expected_source):
    """Internal link for the authorized workflow after a durable attempt claim."""
    def origin():
        return S.remote(store,archive)==expected_source and _origin_refs(store,p.base,p.tagged_input)

    def before_push():
        return owner_guard() is True and origin() and p.valid_from<=clock()<p.expires

    S.need(origin())
    market=S._push_exact_atomic(store,p.base,p.commit,p.files,p.manifest,
                                {p.claim_ref:(p.claim_commit,p.claim_raw)},before_push)
    return Published("published",market,p.manifest)
