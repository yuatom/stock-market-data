"""Private daily fallback intake. Returned prices are candidates, not Store writes.

The trusted host supplies the authorized listing registry, confirmed remaining
included units, and a local credential loader. Nothing is enabled by import.
"""
from datetime import datetime, time, timezone
import hashlib
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from typing import Mapping
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from scripts import retained_price_only_slots as slots
from scripts.retained_price_only_dispatch import ordinary_final_gap_states
from scripts.reviewed_equity_calendar import previous_eligible_eod_session
from scripts.secondary_daily_adapter import normalize_eodhd_regular_ohlc_candidate
from scripts.verify_store_publication import StorePublicationError, _verify_required_manifest

UTC = timezone.utc
ET = ZoneInfo('America/New_York')
LOCAL_LIMIT = 4
SYMBOL = re.compile(r'[A-Z0-9][A-Z0-9.-]{0,14}')


class PrivateEodhdTransportError(RuntimeError):
    def __init__(self, *, stop_primary=False):
        super().__init__('EODHD daily request unavailable')
        self.stop_primary=stop_primary


def request_daily(provider_symbol,target,credential,*,connect=HTTPSConnection):
    """One direct TLS request to the documented EOD endpoint; no redirects or retry."""
    conn=None
    try:
        if (type(provider_symbol) is not str or not provider_symbol.endswith('.US')
                or not SYMBOL.fullmatch(provider_symbol[:-3])
                or type(credential) is not str or not re.fullmatch(r'[A-Za-z0-9._-]{1,512}',credential)):
            raise ValueError
        slots.day(target)
        query=urlencode({'api_token':credential,'from':target,'to':target,'period':'d','fmt':'json'})
        conn=connect('eodhd.com',timeout=12)
        conn.request('GET',f'/api/eod/{provider_symbol}?{query}',
                     headers={'Accept':'application/json','Accept-Encoding':'identity','Connection':'close'})
        response=conn.getresponse()
        if response.status!=200:
            raise PrivateEodhdTransportError(stop_primary=response.status in {401,402,403,429})
        headers=response.getheaders()
        types=[v.split(';',1)[0].strip().lower() for k,v in headers if k.lower()=='content-type']
        encoding=[v.strip().lower() for k,v in headers if k.lower()=='content-encoding']
        if types!=['application/json'] or encoding not in ([],['identity']):
            raise ValueError
        body=response.read(24001)
        if type(body) is not bytes or not 0<len(body)<=24000:
            raise ValueError
        return body
    except PrivateEodhdTransportError:
        raise
    except Exception:
        # Transport exceptions may embed a URL containing the in-memory token.
        raise PrivateEodhdTransportError() from None
    finally:
        if conn is not None:
            try:
                conn.close()
            except (OSError,ValueError):
                pass


def _require_private_directory(directory):
    root = directory.lstat()
    if (directory.resolve() != directory or not stat.S_ISDIR(root.st_mode)
            or root.st_uid != os.getuid() or root.st_mode & 0o077):
        raise ValueError('private directory required')


def _raw_path(local_state,target,symbol):
    base=Path(local_state)
    _require_private_directory(base)
    directory=base/'eodhd-candidates'
    directory.mkdir(mode=0o700,exist_ok=True)
    _require_private_directory(directory)
    return directory/f'{slots.day(target)}-{symbol}.json'


def _retain(local_state,target,symbol,raw):
    dest=_raw_path(local_state,target,symbol)
    with NamedTemporaryFile(dir=dest.parent) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.link(tmp.name,dest,follow_symlinks=False)
    dir_fd=os.open(dest.parent,os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _read_retained(local_state,target,symbol):
    dest=_raw_path(local_state,target,symbol)
    fd=os.open(dest,os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as source:
        entry=os.fstat(source.fileno())
        if (not stat.S_ISREG(entry.st_mode) or entry.st_uid!=os.getuid()
                or entry.st_mode & 0o077 or entry.st_nlink!=1):
            raise ValueError('private retained regular file required')
        return source.read(24001)


def reserve_attempt(local_state, utc_day, target, symbol, included_units_remaining):
    """Atomically record one conservative debit before external I/O."""
    if type(included_units_remaining) is not int or included_units_remaining < 1:
        return 'included_budget_unavailable'
    try:
        directory = Path(local_state)
        _require_private_directory(directory)
        slots.day(utc_day)
        slots.day(target)
        if not SYMBOL.fullmatch(symbol):
            return 'local_state_unavailable'
        db = directory / 'eodhd-attempts.sqlite3'
        fd = os.open(db, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        try:
            entry = os.fstat(fd)
            if not stat.S_ISREG(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_mode & 0o077 or entry.st_nlink != 1:
                return 'local_state_unavailable'
        finally:
            os.close(fd)
        cn = sqlite3.connect(db, timeout=5)
        try:
            with cn:
                cn.execute('BEGIN IMMEDIATE')
                cn.execute('CREATE TABLE IF NOT EXISTS attempts (trade_date TEXT, symbol TEXT, utc_day TEXT, PRIMARY KEY(trade_date, symbol))')
                if cn.execute('SELECT 1 FROM attempts WHERE trade_date=? AND symbol=?', (target,symbol)).fetchone():
                    return 'already_attempted'
                today = cn.execute('SELECT count(*) FROM attempts WHERE utc_day=?', (utc_day,)).fetchone()[0]
                if today >= min(LOCAL_LIMIT, included_units_remaining):
                    return 'included_budget_unavailable'
                cn.execute('INSERT INTO attempts VALUES (?,?,?)', (target,symbol,utc_day))
            return 'reserved'
        finally:
            cn.close()
    except (OSError, sqlite3.Error, ValueError, TypeError, slots.Hold):
        return 'local_state_unavailable'


def _precheck_attempt(local_state,utc_day,target,symbol,included_units_remaining):
    try:
        directory=Path(local_state)
        _require_private_directory(directory)
        path=directory/'eodhd-attempts.sqlite3'
        try:
            entry=path.lstat()
        except FileNotFoundError:
            return 'eligible' if included_units_remaining else 'included_budget_unavailable'
        if (not stat.S_ISREG(entry.st_mode) or entry.st_uid!=os.getuid()
                or entry.st_mode & 0o077 or entry.st_nlink!=1):
            return 'local_state_unavailable'
        cn=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=5)
        try:
            if cn.execute('SELECT 1 FROM attempts WHERE trade_date=? AND symbol=?',(target,symbol)).fetchone():
                return 'already_attempted'
            today=cn.execute('SELECT count(*) FROM attempts WHERE utc_day=?',(utc_day,)).fetchone()[0]
            return 'eligible' if today<min(LOCAL_LIMIT,included_units_remaining) else 'included_budget_unavailable'
        finally:
            cn.close()
    except (OSError,sqlite3.Error,TypeError,ValueError):
        return 'local_state_unavailable'


def _readback(store, commit):
    try:
        return slots.oid(commit) and slots.remote(store, slots.MAIN) == commit and slots.remote(store, slots.TAG+commit) == commit
    except (OSError, ValueError, slots.Hold):
        return False


def _same_ordinary_publication(store,commit,day,target,publication,run_id,compute_commit):
    try:
        if (not isinstance(publication, Mapping) or publication.get('status')!='durability_verified'
                or publication.get('store_commit_sha')!=commit or publication.get('remote_main_sha')!=commit
                or publication.get('durability_ref')!=slots.TAG+commit
                or type(run_id) is not str or not re.fullmatch(r'[1-9][0-9]{0,19}',run_id)):
            return False
        if not slots.oid(compute_commit):
            return False
        token=hashlib.sha256((run_id+'-1').encode()).hexdigest()[:16]
        prefix=slots.ROOT+f'collector-state/{day[:7]}/{day}-previous_session_eod-'
        path=prefix+token+'-conflicts.json'
        request=f'scheduled-{day}-previous_session_eod'
        manifest_path=prefix+hashlib.sha256(request.encode()).hexdigest()[:16]+'-publication.json'
        graph=slots.val(store,'rev-list','--parents','-n1',commit).split()
        if len(graph)!=2 or graph[0]!=commit:
            return False
        parent=graph[1]
        changes=slots.val(store,'diff-tree','--no-commit-id','--no-renames','--name-status','-r',
                          parent,commit,'--',path,manifest_path).splitlines()
        if f'A\t{path}' not in changes or not any(f'{status}\t{manifest_path}' in changes for status in ('A','M')):
            return False
        refs=_verify_required_manifest(store,commit,manifest_path)
        matches=[r for r in refs if r.get('path')==path]
        if len(matches)!=1 or matches[0] not in publication['verified_required_outputs']:
            return False
        manifest=json.loads(slots.read(store,commit,manifest_path))
        if (manifest.get('request_id')!=request or manifest.get('trade_date')!=day
                or manifest.get('stage')!='previous_session_eod'):
            return False
        raw=slots.read(store,commit,path)
        if type(raw) is not bytes or len(raw)>4_000_000 or slots.blob(raw)!=matches[0].get('blob_sha'):
            return False
        def unique(items):
            result={}
            for key,value in items:
                if key in result:
                    raise ValueError
                result[key]=value
            return result
        diag=json.loads(raw,object_pairs_hook=unique)
        inv=diag['invocation']
        input_sha=diag.get('store_input_sha')
        if (diag.get('compute_sha')!=compute_commit or not slots.oid(input_sha)
                or slots.git(store,'merge-base','--is-ancestor',input_sha,parent,allow_fail=True).returncode != 0):
            return False
        return (diag.get('schema_version')==1 and diag.get('trade_date')==day
            and diag.get('diagnostic_authority')=='non_authoritative_conflict_evidence'
            and inv.get('mode')=='previous_session_eod' and inv.get('event')=='schedule'
            and inv.get('run_id')==run_id and inv.get('run_attempt')=='1'
            and inv.get('invocation_id')==run_id+'-1'
            and inv.get('repository')=='yuatom/stock-market-data' and inv.get('workflow')=='Market Data Collector'
            and diag['ordinary_target_progress'].get('accounting_et_date')==day
            and diag['ordinary_target_progress'].get('target_eod_session')==target)
    except (OSError,ValueError,TypeError,KeyError,AttributeError,StorePublicationError,slots.Hold):
        return False


def _utc_now():
    return datetime.now(UTC)


def collect_candidates(*, store, primary_commit, universe, approved_provider_symbols,
                       local_state, included_units_remaining, load_credential, publication,
                       run_id, compute_commit, fetch=request_daily, clock=_utc_now, attempt_backend=None):
    """Sample only approved exact gaps after ordinary Store publication.

    `fetch(provider_symbol, target, credential)` does exactly one request and
    does not print the response. The caller separately authenticates provenance
    and uses the existing Store writer for approved publication.
    """
    outcomes = {}
    candidates = {}
    now = clock()
    if (not isinstance(now,datetime) or now.utcoffset() is None
            or not isinstance(universe,Mapping) or not isinstance(approved_provider_symbols,Mapping)
            or type(included_units_remaining) is not int or included_units_remaining < 0):
        return dict(outcomes=outcomes,candidates=candidates)
    ny = now.astimezone(ET)
    day = ny.date().isoformat()
    target = previous_eligible_eod_session(day)
    if (not target or not time(7,5) <= ny.time() < time(9,30)
            or not _readback(store,primary_commit)
            or not _same_ordinary_publication(store,primary_commit,day,target,publication,run_id,compute_commit)):
        return dict(outcomes=outcomes,candidates=candidates)
    utc_day=now.astimezone(UTC).date().isoformat()
    def current_window():
        at=clock()
        if not isinstance(at,datetime) or at.utcoffset() is None:
            return False
        local=at.astimezone(ET)
        return (at.astimezone(UTC).date().isoformat()==utc_day and local.date().isoformat()==day
                and time(7,5)<=local.time()<time(9,30))

    eligible = {symbol:universe[symbol] for symbol,provider in approved_provider_symbols.items()
                if isinstance(symbol,str) and SYMBOL.fullmatch(symbol) and provider == symbol+'.US' and symbol in universe}
    states = ordinary_final_gap_states(store,primary_commit,target,universe=eligible)
    if attempt_backend is None:
        def prior_attempt(utc,target,symbol,budget):
            return _precheck_attempt(local_state,utc,target,symbol,budget)
        def claim_attempt(utc,target,symbol,budget):
            return reserve_attempt(local_state,utc,target,symbol,budget)
    else:
        prior_attempt=attempt_backend.precheck
        claim_attempt=attempt_backend.reserve
    credential = None
    for symbol in eligible:
        if states.get(symbol) != 'verified_exact_target_gap':
            continue
        if not _readback(store,primary_commit):
            outcomes[symbol] = 'primary_changed'
            break
        if not current_window():
            outcomes[symbol] = 'outside_current_window'
            break
        claim = prior_attempt(utc_day,target,symbol,included_units_remaining)
        provider_symbol = approved_provider_symbols[symbol]
        if claim == 'already_attempted':
            try:
                raw = _read_retained(local_state,target,symbol)
                candidates[symbol] = normalize_eodhd_regular_ohlc_candidate(
                    raw,requested_provider_symbol=provider_symbol,trade_date=target)
                outcomes[symbol] = 'retained_candidate'
            except (OSError, ValueError, slots.Hold):
                outcomes[symbol] = claim
            continue
        if claim != 'eligible':
            outcomes[symbol] = claim
            continue
        try:
            if credential is None:
                credential = load_credential()
                if type(credential) is not str or not credential:
                    raise ValueError
        except Exception:
            outcomes[symbol] = 'credential_unavailable'
            break
        if not _readback(store,primary_commit):
            outcomes[symbol] = 'primary_changed'
            break
        if not current_window():
            outcomes[symbol] = 'outside_current_window'
            break
        claim=claim_attempt(utc_day,target,symbol,included_units_remaining)
        if claim!='reserved':
            outcomes[symbol]=claim
            continue
        # If locking consumed the remaining scope, keep the claim rather
        # than opening a race by refunding an issued request identity.
        if not _readback(store,primary_commit):
            outcomes[symbol]='primary_changed'
            break
        if not current_window():
            outcomes[symbol]='outside_current_window'
            break
        try:
            raw = fetch(provider_symbol,target,credential)
            candidate = normalize_eodhd_regular_ohlc_candidate(
                raw,requested_provider_symbol=provider_symbol,trade_date=target)
            _retain(local_state,target,symbol,raw)
            candidates[symbol] = candidate
            outcomes[symbol] = 'candidate'
        except PrivateEodhdTransportError as exc:
            outcomes[symbol] = 'provider_held' if exc.stop_primary else 'unavailable'
            if exc.stop_primary:
                break
        except Exception:
            outcomes[symbol] = 'unavailable'
    return dict(outcomes=outcomes,candidates=candidates)
