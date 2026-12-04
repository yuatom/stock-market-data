"""Read-only proof construction for native ordinary suffixes.

The caller must acquire GitHub objects from authenticated, exact read-only
endpoints and supply an independently approved scope. This module builds a
source witness only: it never interprets or issues production write permission.
"""
from datetime import date
from hashlib import sha1, sha256
import json
import re

COMPUTE_REPO = "yuatom/stock-market-data"
COMPUTE_ID = 1335059162
ACTOR = ("yuatom", 10399225)
STORE = "data/market-data/"

class Hold(ValueError):
    pass

def need(ok):
    if not ok:
        raise Hold("retained ordinary source not proven")

def sha(s):
    return isinstance(s,str) and re.fullmatch(r"[0-9a-f]{40}",s)

def literal(s):
    return isinstance(s,str) and all(re.fullmatch(r"[A-Za-z0-9._-]+",p) and p not in (".","..") for p in s.split("/"))

def decode(row):
    body=row["body"].encode("utf-8")
    need(0<len(body)<=1024*1024 and sha(row["sha"]))
    need(sha1(f"blob {len(body)}\0".encode()+body).hexdigest()==row["sha"])
    return json.loads(body)

def successful_run(row, number, event, workflow_id, workflow_path, branch, head):
    need(type(number) is int and number > 0 and row["id"]==number and
         row["event"]==event and row["workflow_id"]==workflow_id and row["path"]==workflow_path and
         row["head_branch"]==branch and row["head_sha"]==head and type(row["run_attempt"]) is int and
         row["run_attempt"]==1 and row["conclusion"]=="success")
    need(all(row[k]["full_name"]==COMPUTE_REPO and row[k]["id"]==COMPUTE_ID for k in ("repository","head_repository")))
    need(all((row[k]["login"],row[k]["id"])==ACTOR for k in ("actor","triggering_actor")))

def prove(data,scope):
    try:
        return _prove(data,scope)
    except Hold:
        raise
    except (KeyError,TypeError,AttributeError,ValueError,UnicodeError) as exc:
        raise Hold("retained ordinary source not proven") from exc

def _prove(data,scope):
    day=scope["accounting_day"]
    need(date.fromisoformat(day).isoformat()==day)
    symbols=scope["symbols"]
    need(type(symbols) in (tuple,list) and 1<=len(symbols)<=2 and len(set(symbols))==len(symbols) and
         all(isinstance(s,str) and re.fullmatch(r"[A-Z][A-Z0-9.]{0,14}",s) for s in symbols))
    source=scope["source_run"]; sibling=scope["sibling_run"];compute=scope["compute"];ctrl=scope["origin_control"];pin=scope["private_store"]
    need(all(sha(x) for x in (compute,ctrl,pin)))
    successful_run(data["origin"],source,"push",335202210,".github/workflows/market-data-collector.yml","collector-requests",ctrl)
    successful_run(data["sibling"],sibling,"workflow_run",436584187,".github/workflows/ordinary-eod-after-premarket.yml","main",compute)
    control=decode(data["control"])
    need(control["schema_version"]==1 and control["trade_date"]==day and control["stage"]==control["mode"]=="premarket" and
         control["market_data_contract_sha"]==compute and control["research_repository"]=="yuatom/stock-dairy")
    tag=data["tag"]
    need(tag["ref"]=="refs/tags/market-data-read/"+pin and tag["object"]["type"]=="commit" and tag["object"]["sha"]==pin)
    commit=data["commit"]
    diag=decode(data["diagnostic"]); man=decode(data["manifest"])
    anchor=diag["ordinary_pre_origin"]
    need(anchor["kind"]=="verified_original_premarket_control_v1" and
         anchor["source_run_id"]==str(source) and anchor["control_sha"]==ctrl and anchor["control_blob_sha"]==data["control"]["sha"])
    need(sha(diag["store_input_sha"]) and commit["sha"]==pin and commit["parents"]==[diag["store_input_sha"]])
    req=f"ordinary-pre-catchup-{day}-{source}"
    inv=diag["invocation"]
    need(diag["schema_version"]==1 and diag["diagnostic_authority"]=="non_authoritative_conflict_evidence" and
         diag["trade_date"]==day and diag["compute_sha"]==compute and
         inv["repository"]==COMPUTE_REPO and inv["event"]=="workflow_run" and inv["mode"]=="previous_session_eod" and
         inv["request_id"]==req and inv["run_id"]==str(sibling) and inv["run_attempt"]=="1" and inv["invocation_id"]==str(sibling)+"-1")
    need(man["schema_version"]==1 and man["request_id"]==req and man["stage"]=="previous_session_eod" and man["trade_date"]==day)
    mpath=STORE+f"collector-state/{day[:7]}/{day}-previous_session_eod-{sha256(req.encode()).hexdigest()[:16]}-publication.json"
    diagnostic_prefix=STORE+f"collector-state/{day[:7]}/{day}-previous_session_eod-"
    dpath=data["diagnostic"]["path"]
    need(data["manifest"]["path"]==mpath and
         re.fullmatch(re.escape(diagnostic_prefix)+r"[0-9a-f]{16}-conflicts\.json",dpath))
    expected={}
    for row in man["required_outputs"]:
        path=STORE+row["path"]
        need(literal(row["path"]) and path not in expected and sha(row["blob_sha"]))
        expected[path]=row["blob_sha"]
    need(0<len(expected)<=160 and mpath not in expected and expected.get(dpath)==data["diagnostic"]["sha"])
    expected[mpath]=data["manifest"]["sha"]
    actual={}
    for row in commit["files"]:
        p=row["filename"]
        need(literal(p) and p.startswith(STORE) and p not in actual and sha(row["sha"]) and row["status"] in ("added","modified"))
        actual[p]=(row["sha"],row["status"])
    need({k:a[0] for k,a in actual.items()}==expected and actual[mpath][1]=="added" and actual[dpath][1]=="added")
    result={}
    for symbol in symbols:
        path=diag["retained_price_packet_candidates"][symbol]
        x=re.fullmatch(rf"collector-state/{day[:7]}/price-only-([0-9a-f]{{64}})\.json",path)
        evidence=actual.get(STORE+path)
        need(bool(x) and evidence is not None and evidence[1]=="added" and diag["ordinary_final_price_states"][symbol]=="verified_gap")
        result[symbol]={"path":path,"blob":evidence[0],"body_sha256":x.group(1)}
    return result


def verify_durable_origin(data, scope, acquired_receipt):
    """Bind historical packets to the protected occurrence and real Verify steps.

    All receipt objects must have been fetched by the trusted caller; this
    remains source evidence, not permission to publish in a new invocation.
    """
    from datetime import datetime
    from scripts import ordinary_eod_pre_origin as live
    from scripts import retained_price_only_slots as slots
    from scripts import private_writer_single_request as claims
    try:
        witnesses = prove(data, scope)
        day = scope['accounting_day']
        source, sibling = str(scope['source_run']), str(scope['sibling_run'])
        pin = scope['compute']
        docs = {}
        for key, rid in [('origin', source), ('sibling', sibling)]:
            base = f'/repos/{COMPUTE_REPO}/actions/runs/{rid}/attempts/1'
            docs[base] = acquired_receipt[key+'_run']
            jobs = acquired_receipt[key+'_jobs']
            docs[base+'/jobs?per_page=30'] = dict(jobs=jobs, total_count=len(jobs))
        def get(method, path):
            need(method == 'GET' and path in docs)
            return 200, slots.encode(docs[path])
        observed = datetime.fromisoformat(acquired_receipt['sibling_run']['updated_at'])
        need(live.H._day(observed) == day)
        def exact_control(commit, path):
            need(commit == scope['origin_control'] and path == live.CONTROL_FILE)
            return data['control']['body'].encode('utf-8')
        original = live.verify_origin(source, scope['origin_control'], pin, now=observed,
                                      read_control=exact_control, request=get)
        need(original is not None and original.binding() == decode(data['diagnostic'])['ordinary_pre_origin'])
        created, verified = live._sibling_receipt(sibling, pin, 436584187, observed, get)
        need(original.completed_at <= created <= verified)
        claim = acquired_receipt['claim_ref']
        ancestry = acquired_receipt['claim_ancestry']
        raw = acquired_receipt['claim_payload']
        ref = claims._request_ref(claims._ORDINARY_ROUTE, day, 'previous-session',
                                  frozenset({claims._ORDINARY_ROUTE}))
        need(claim['ref'] == ref and claim['object']['type'] == 'commit' and sha(claim['object']['sha']) and
             ancestry['parents'] == [] and ancestry['tree'] == [['request.json', '100644', raw['sha']]])
        exact = dict(schema_version=1, identity=dict(route=claims._ORDINARY_ROUTE,
                     request_day=day, request_id='previous-session'), payload_sha=original.control_sha,
                     run_id=sibling, ordinary_occurrence=dict(entrypoint='pre_sibling',
                     target_session=original.target))
        need(decode(raw) == exact and raw['body'].encode('utf-8') == slots.encode(exact))
        return witnesses
    except Hold:
        raise
    except (KeyError, ValueError, TypeError, AttributeError, slots.Hold) as exc:
        raise Hold("retained ordinary durable source not proven") from exc
