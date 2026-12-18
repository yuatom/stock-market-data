"""Read-only deduplication for the scheduled fixed regular opening windows."""
import argparse
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import re
from pathlib import Path

from close_publication_reuse import DATA, ET, FEEDS, _file, _sha, _time
from collection_universe import intraday_universe, load_collection_universe
from build_deterministic_metric_proof import INTRADAY_PRICE_SOURCES
from market_data_collection import _fact_timestamp, _full_window_from_one_provider
from reviewed_equity_calendar import scheduled_close
from verify_store_publication import _git, _one_remote_ref, _verify_required_manifest


INCREMENTS = {
    'open_15m': ('09:30','09:45'),
    'open_30m': ('09:45','10:00'),
    'open_60m': ('10:00','10:30'),
}
PREVIOUS={'open_30m':'open_15m','open_60m':'open_30m'}


class ReuseHold(RuntimeError):
    pass


def _need(ok):
    if not ok:
        raise ReuseHold("OPEN_REUSE_EVIDENCE_UNCONFIRMED")


def _producer_request_matches(request, day, stage):
    if type(request) is not str:
        return False
    hhmmss = r'(?:[01][0-9]|2[0-3])[0-5][0-9][0-5][0-9]'
    owner = f"open{stage.split('_')[1][:-1]}-{day.replace('-', '')}-{hhmmss}-et-[0-9]{{2}}"
    if request == f'scheduled-{day}-{stage}' or re.fullmatch(owner + '-collector', request):
        return True
    # The normal report has used these fixed collector IDs on the same
    # production window. Matching a name is not proof of publication.
    if stage in ('open_30m', 'open_60m') and re.fullmatch(owner + '-fixed', request):
        return True
    if stage == 'open_30m':
        return False
    return re.fullmatch('collector-' + owner, request) is not None


def _canonical_snapshot(repo,pin,day,stage,base,latest,current):
    pointer,pblob=latest
    snapshot_path=pointer['snapshot_path']
    _need(type(pointer['schema_version']) is int and pointer['schema_version']==1
          and re.fullmatch(re.escape(base+'/'+stage)+r'-[0-9]{6}-et\.json',snapshot_path))
    snapshot,sblob=_file(repo,pin,DATA+snapshot_path,expected=pointer['snapshot_blob_sha'])
    increment_end=INCREMENTS[stage][1]
    cutoff=datetime.fromisoformat(f'{day}T{increment_end}:00').replace(tzinfo=ET)
    window={'start':'09:30','end':increment_end}
    generated=_time(snapshot['generated_at'])
    _need(type(snapshot['schema_version']) is int and snapshot['schema_version']==1
          and snapshot['trade_date']==day and snapshot['stage']==stage
          and snapshot['snapshot_id']==pointer['snapshot_id']==Path(snapshot_path).stem
          and snapshot['target_window']==window and snapshot['generated_at']==pointer['generated_at']
          and cutoff<=generated<=current)
    return snapshot,sblob,snapshot_path,pblob,generated


def _producer(repo,pin,day,stage,required,inherited,current):
    matched = _matching_producers(repo, pin, day, stage, required, inherited)
    if not matched and stage == 'open_15m':
        # Open30 may materialize its first-window predecessor in the very
        # same commit. A later receipt may not attest existing orphan data.
        matched = _matching_producers(repo, pin, day, 'open_30m', required, (),
                                      same_commit_open15_at=current)
    _need(len(matched) == 1)


def _matching_producers(repo,pin,day,stage,required,inherited,*,same_commit_open15_at=None):
    prefix=f"{DATA}collector-state/{day[:7]}/{day}-{stage}-"
    candidates=[p for p in _git(repo,'ls-tree','-r','--name-only',pin,'--',
        prefix.rsplit('/',1)[0]).stdout.splitlines()
        if re.fullmatch(re.escape(prefix)+r'[0-9a-f]{16}-publication\.json',p)]
    _need(len(candidates)<=48)
    matched=[]
    for path in candidates:
        doc,blob=_file(repo,pin,path)
        outputs=doc['required_outputs']
        if not (type(outputs) is list and 0<len(outputs)<=320):
            continue
        pairs={(DATA+r['path'],r['blob_sha']) for r in outputs}
        if not required <= pairs:
            continue
        request=doc['request_id']
        _need(type(doc['schema_version']) is int and doc['schema_version']==1
              and doc['trade_date']==day and doc['stage']==stage
              and _producer_request_matches(request,day,stage)
              and path==prefix+hashlib.sha256(request.encode()).hexdigest()[:16]+'-publication.json')
        hist=_git(repo,'log','--first-parent','-n','2','--diff-filter=A','--format=%H',pin,'--',path).stdout.splitlines()
        _need(len(hist)==1)
        issuer=_sha(hist[0])
        _file(repo,issuer,path,expected=blob)
        parent=_git(repo,'rev-list','--parents','-n','1',issuer).stdout.split()
        _need(len(parent)==2 and parent[0]==issuer)
        # All evidence for this isolated incremental window must be produced
        # by this publication. A later manifest cannot attest old orphan data.
        changed=set(_git(repo,'diff-tree','--no-commit-id','--name-only','-r',parent[1],issuer).stdout.splitlines())
        _need({p for p,_ in required}|{path} <= changed)
        verified=_verify_required_manifest(repo,issuer,path)
        _need(len(outputs)==len(pairs) and pairs=={(r['path'],r['blob_sha']) for r in verified})
        if same_commit_open15_at is not None:
            stem = f'snapshots/{day[:7]}/{day}/open_30m'
            latest = DATA + stem + '/latest.json'
            later,sblob,rel,pblob,_ = _canonical_snapshot(
                repo,issuer,day,'open_30m',stem,_file(repo,issuer,latest),same_commit_open15_at)
            later_path = DATA + rel
            _need({(latest,pblob),(later_path,sblob)} <= pairs
                  and {latest,later_path} <= changed)
            predecessor_rows = [(DATA+r['path'],r['blob_sha']) for r in later['data_refs']
                                if r['window'] == '09:30-09:45']
            predecessor_refs = set(predecessor_rows)
            required_captures = {(p,blob) for p,blob in required if p.startswith(DATA+'sessions/')}
            _need(len(predecessor_rows) == len(predecessor_refs) and predecessor_refs == required_captures)
        if inherited:
            # Freeze predecessor identity at THIS producer, never resolve a
            # newer predecessor pointer from current Store. Same-commit auto
            # predecessors must occur in this producer's manifest as well.
            previous=PREVIOUS[stage]
            stem=f'snapshots/{day[:7]}/{day}/{previous}'
            prev_pointer,pblob=_file(repo,issuer,DATA+stem+'/latest.json')
            prev_path=prev_pointer['snapshot_path']
            _need(re.fullmatch(re.escape(stem+'/'+previous)+r'-[0-9]{6}-et\.json',prev_path))
            prev_snap,pstamp=_file(repo,issuer,DATA+prev_path,expected=prev_pointer['snapshot_blob_sha'])
            _need(prev_snap['stage']==previous and prev_snap['trade_date']==day
                  and prev_snap['target_window']=={'start':'09:30','end':INCREMENTS[previous][1]}
                  and prev_snap['snapshot_id']==prev_pointer['snapshot_id']
                  and prev_snap['data_refs']==inherited)
            old_refs={(DATA+r['path'],r['blob_sha']) for r in inherited}
            old_refs|={(DATA+stem+'/latest.json',pblob),(DATA+prev_path,pstamp)}
            for old_path,old_blob in old_refs:
                _file(repo,issuer,old_path,expected=old_blob)
                if old_path in changed:
                    _need((old_path,old_blob) in pairs)
                else:
                    _file(repo,parent[1],old_path,expected=old_blob)
        _need(_one_remote_ref(repo,'origin','refs/tags/market-data-read/'+issuer)==issuer)
        matched.append(issuer)
    return matched


def _decide(repo,day,stage,pin,expected,now):
    _need(stage in INCREMENTS and scheduled_close(day) is not None and expected)
    current=now.astimezone(ET)
    _need(now.utcoffset() is not None and current.date().isoformat()==day)
    increment_start,increment_end=INCREMENTS[stage]
    cutoff=datetime.fromisoformat(f"{day}T{increment_end}:00").replace(tzinfo=ET)
    if current<cutoff:
        return "collect"  # Preserve the original admitted opening prewarm.
    _sha(pin)
    _need(_git(repo,'rev-parse','HEAD').stdout.strip()==pin
          and not _git(repo,'status','--porcelain','--untracked-files=all').stdout.strip()
          and _one_remote_ref(repo,'origin','refs/heads/main')==pin)
    base=f"snapshots/{day[:7]}/{day}/{stage}"
    pointer_path=DATA+base+'/latest.json'
    latest=_file(repo,pin,pointer_path,optional=True)
    if latest is None:
        # A pointer genuinely absent at a fresh exact main is not evidence
        # another invocation has paid for this window.
        _need(_one_remote_ref(repo,'origin','refs/heads/main')==pin)
        return "collect"
    snapshot,sblob,snapshot_path,pblob,generated = _canonical_snapshot(repo,pin,day,stage,base,latest,current)
    required={(pointer_path,pblob),(DATA+snapshot_path,sblob)}
    refs=snapshot['data_refs']; missing=snapshot['missing']; coverage=snapshot['coverage']
    inc_scope=coverage['increment']; stage_scope=coverage['stage_snapshot']
    inc_missing=inc_scope['missing_symbols']
    inherited_count=coverage['inherited_ref_count']
    _need(type(refs) is list and 0<len(refs)<=3*len(expected)<=384 and type(missing) is list
          and type(inc_missing) is list
          and len(inc_missing)==len(set(inc_missing)) and set(inc_missing)<=set(expected)
          and len(missing)==len(set(missing)) and set(missing)<=set(expected)
          and type(inherited_count) is int and 0<=inherited_count<len(refs)
          and (stage in PREVIOUS or inherited_count==0)
          and coverage['total_ref_count']==len(refs)
          and coverage['symbols_requested_in_increment']==len(expected)
          and coverage['symbols_available_in_increment']==len(refs)-inherited_count
          and coverage['symbols_missing_in_increment']==len(inc_missing)
          and stage_scope['symbols_required']==len(expected))
    inherited=refs[:inherited_count]
    qualified={}; complete=set(); seen=set(); cumulative={}
    prior_windows={f'{lo}-{hi}':(lo,hi) for lo,hi in INCREMENTS.values() if hi<=increment_start}
    for i,ref in enumerate(refs):
        path=ref['path']; provider=ref['provider']; symbol=ref['symbol']
        current_increment=i>=inherited_count
        lo,hi=(increment_start,increment_end) if current_increment else prior_windows[ref['window']]
        interval=f'{lo}-{hi}'
        stem=f"sessions/{day[:7]}/{day}/regular/{interval.replace(':','')}/{provider}/"
        _need(symbol in expected and (symbol,interval) not in seen and provider in FEEDS
              and re.fullmatch(re.escape(stem)+r'[A-Za-z0-9_-]+\.json',path)
              and ref['window']==interval and ref['reason_class']=='success'
              and ref['kind'] in ('regular_intraday_capture','sector_context_capture','cross_asset_proxy_capture'))
        seen.add((symbol,interval))
        capture,oid=_file(repo,pin,DATA+path,expected=ref['blob_sha'])
        capture_cutoff=datetime.fromisoformat(f"{day}T{hi}:00").replace(tzinfo=ET)
        _need(capture['trade_date']==day and capture['provider']==provider and capture['session']=='regular'
              and capture['window']=={'start':lo,'end':hi} and capture['feed_scope']==FEEDS[provider]
              and capture_cutoff<=_time(capture['generated_at'])<=generated)
        facts=capture['qualified_facts']
        _need(type(facts) is list and 0<len(facts)<=1000)
        for fact in facts:
            spec=INTRADAY_PRICE_SOURCES.get((provider,fact['source_contract']))
            stamp=_fact_timestamp(fact,day,lo,hi)
            source_stamp=_fact_timestamp({'event_time':fact['source_timestamp']},day,lo,hi)
            _need(spec and fact['session']=='regular'
                  and fact['symbol']==symbol and fact['asset_class']==expected[symbol]
                  and stamp is not None and stamp==source_stamp)
            price=fact[spec['price_field']]
            _need(type(price) in (int,float) and Decimal(str(price)).is_finite() and Decimal(str(price))>0)
        cumulative.setdefault((symbol,provider),[]).extend(facts)
        if current_increment:
            qualified[symbol]=facts
            if _full_window_from_one_provider(facts,day,lo,hi):
                complete.add(symbol)
            required.add((DATA+path,oid))
    _need(set(qualified)==set(expected)-set(inc_missing))
    if stage=='open_15m':
        _need(set(missing)==set(inc_missing))
    inc_complete=inc_scope['complete']; stage_complete=stage_scope['complete']
    _need(type(inc_complete) is bool and type(stage_complete) is bool
          and (not inc_complete or complete==set(expected)))
    reuse_complete=False
    if stage_complete:
        # The publisher's stage coverage describes a minute grid, which can
        # legitimately contain successive provider-affine intervals. Verify
        # that exact grid first so a fabricated complete flag still holds.
        by_symbol={}
        for (symbol,_provider),facts in cumulative.items():
            by_symbol.setdefault(symbol,[]).extend(facts)
        producer_grid={symbol for symbol,facts in by_symbol.items()
            if _full_window_from_one_provider(facts,day,'09:30',increment_end)}
        _need(inc_complete and not missing and producer_grid==set(expected))
        # Never promote such a mixed-provider result to strictly comparable
        # complete coverage. It is still durable and suppresses a duplicate.
        native_grid={symbol for (symbol,_provider),facts in cumulative.items()
            if _full_window_from_one_provider(facts,day,'09:30',increment_end)}
        reuse_complete=native_grid==set(expected)
    if stage in PREVIOUS:
        pr=f'proofs/deterministic-metrics/{day[:7]}/{day}/{stage}'
        proof_latest,proof_latest_oid=_file(repo,pin,DATA+pr+'/latest.json')
        _need(type(proof_latest['schema_version']) is int and proof_latest['schema_version']==1
              and proof_latest['snapshot_path']==snapshot_path and proof_latest['snapshot_blob_sha']==sblob
              and proof_latest['snapshot_id']==snapshot['snapshot_id'])
        proof_path=proof_latest['proof_path']
        _need(re.fullmatch(re.escape(pr)+r'/[0-9a-f]{40}/'+re.escape(snapshot['snapshot_id'])+r'\.json',proof_path))
        proof,proof_oid=_file(repo,pin,DATA+proof_path,expected=proof_latest['proof_blob_sha'])
        compute_pin=proof_path.split('/')[-2]
        # The originating writer already rebuilt/verified the proof before
        # publishing. Bind those exact bytes; don't rebuild using later EOD.
        _need(type(proof['schema_version']) is int and proof['schema_version']==1
              and proof['proof_kind']=='stock_dairy_deterministic_metrics'
              and proof['trade_date']==day and proof['stage']==stage
              and proof['generated_at']==snapshot['generated_at']
              and proof['data_plane_commit_sha']==compute_pin
              and proof['snapshot']==dict(path=snapshot_path,blob_sha=sblob,snapshot_id=snapshot['snapshot_id']))
        required|={(DATA+pr+'/latest.json',proof_latest_oid),(DATA+proof_path,proof_oid)}
    _producer(repo,pin,day,stage,required,inherited,current)
    _need(_one_remote_ref(repo,'origin','refs/heads/main')==pin)
    return "complete" if reuse_complete else "partial"


def decide(repo,day,stage,pin,expected,*,now=None):
    try:
        return _decide(repo,day,stage,pin,expected,now or datetime.now(timezone.utc))
    except Exception as exc:
        raise ReuseHold("OPEN_REUSE_EVIDENCE_UNCONFIRMED") from exc


def main():
    p=argparse.ArgumentParser()
    for key in ('repo','trade-date','stage','pin','universe','result'):
        p.add_argument('--'+key,required=True)
    a=p.parse_args()
    try:
        expected=dict(intraday_universe(load_collection_universe(Path(a.universe))))
        result=decide(Path(a.repo),a.trade_date,a.stage,a.pin,expected)
        with Path(a.result).open('x',encoding='ascii') as output:
            output.write(result+'\n')
        return 0
    except Exception:
        print("OPEN_REUSE_EVIDENCE_UNCONFIRMED")
        return 2


if __name__=='__main__':
    raise SystemExit(main())
