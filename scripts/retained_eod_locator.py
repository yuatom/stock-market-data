"""Find one private normalized EOD candidate, never fetch or admit any price.

The caller supplies the producing commit after independently obtaining its
retention proof. This helper verifies the exact local retention ref and object
closure again. Unknown/missing evidence returns None and has no side effects.
"""
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


def retained_packet(*, repo: Path, commit: str, manifest: str, diagnostic: str,
                    execution_day: str, symbol: str, session: str):
    if (not all(type(x) is str for x in (commit,manifest,diagnostic,execution_day,symbol,session))
        or not re.fullmatch('[0-9a-f]{40}',commit)
        or not re.fullmatch('[A-Z0-9][A-Z0-9.-]{0,19}',symbol)):
        return None
    try:
        if (date.fromisoformat(execution_day).isoformat()!=execution_day
            or date.fromisoformat(session).isoformat()!=session or session>=execution_day):
            return None
        root='data/market-data/'
        prefix=f'collector-state/{execution_day[:7]}/{execution_day}-previous_session_eod'
        if not re.fullmatch(re.escape(prefix)+r'-[0-9a-f]{16}-publication\.json',manifest):return None
        if not re.fullmatch(re.escape(prefix)+r'-[0-9a-f]{16}-conflicts\.json',diagnostic):return None

        def git(*args):
            env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
            env.update(GIT_NO_LAZY_FETCH='1',GIT_NO_REPLACE_OBJECTS='1',GIT_TERMINAL_PROMPT='0',
                       GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_SYSTEM='/dev/null',GIT_CONFIG_GLOBAL='/dev/null')
            return subprocess.check_output(['git','-C',str(repo),'--no-replace-objects',
                '-c','protocol.allow=never','-c','core.hooksPath=/dev/null',*args],
                env=env,stderr=subprocess.DEVNULL,timeout=10)
        if git('show-ref','--hash','--verify','refs/tags/market-data-read/'+commit).decode().strip()!=commit:
            return None
        parents=git('rev-list','--parents','-n1',commit).decode().split()
        if len(parents)!=2 or parents[0]!=commit:return None
        def path_state(path):
            line=git('diff-tree','--no-commit-id','--no-renames','--name-status','-r',
                     parents[1],commit,'--',root+path).decode().strip()
            fields=line.split('\t')
            return fields[0] if len(fields)==2 and fields[1]==root+path else None
        def read(path,expected=None):
            m=re.fullmatch(rb'100644 blob ([0-9a-f]{40})\t'+re.escape((root+path).encode())+rb'\x00',
                           git('ls-tree','-z',commit,'--',root+path))
            if not m or expected is not None and m[1].decode()!=expected:raise ValueError()
            oid=m[1].decode()
            if not 0<int(git('cat-file','-s',oid))<=4_000_000:raise ValueError()
            return git('cat-file','blob',oid)
        def strict(raw):
            def unique(pairs):
                d={}
                for k,v in pairs:
                    if k in d:raise ValueError()
                    d[k]=v
                return d
            def nonfinite(*_):raise ValueError()
            x=json.loads(raw,object_pairs_hook=unique,parse_constant=nonfinite)
            if type(x) is not dict:raise ValueError()
            return x
        if path_state(manifest) not in ('A','M') or path_state(diagnostic)!='A':return None
        m=strict(read(manifest))
        if (m.get('schema_version')!=1 or m.get('trade_date')!=execution_day
             or m.get('stage')!='previous_session_eod'):return None
        request=m.get('request_id')
        if type(request) is not str or not request or not manifest.endswith('-'+hashlib.sha256(request.encode()).hexdigest()[:16]+'-publication.json'):return None
        refs=m.get('required_outputs')
        if type(refs) is not list or not refs:return None
        by_path={}
        for r in refs:
            if (type(r) is not dict or set(r)!= {'path','blob_sha'} or type(r['path']) is not str
                or r['path'] in by_path or type(r['blob_sha']) is not str or not re.fullmatch('[0-9a-f]{40}',r['blob_sha'])):return None
            by_path[r['path']]=r['blob_sha']
        d=strict(read(diagnostic,by_path[diagnostic]))
        if (d.get('schema_version')!=1 or d.get('trade_date')!=execution_day
            or d.get('diagnostic_authority')!='non_authoritative_conflict_evidence'):return None
        i=d['invocation']; invocation=i.get('invocation_id')
        if (i.get('mode')!='previous_session_eod' or type(invocation) is not str or not invocation
            or not diagnostic.endswith('-'+hashlib.sha256(invocation.encode()).hexdigest()[:16]+'-conflicts.json')):return None
        path=d['retained_price_packet_candidates'][symbol]
        if (type(path) is not str or not re.fullmatch(rf'collector-state/{re.escape(execution_day[:7])}/price-only-[0-9a-f]{{64}}\.json',path)
             or path_state(path)!='A'):return None
        raw=read(path,by_path[path]);packet=strict(raw)
        if (not path.endswith('/price-only-'+hashlib.sha256(raw).hexdigest()+'.json')
            or packet.get('kind')!='normalized_daily_price_only_evidence' or packet.get('schema_version')!=1
            or packet.get('symbol')!=symbol or packet.get('execution_day')!=execution_day
            or type(packet.get('records')) is not list):return None
        rows=[r for r in packet['records'] if type(r) is dict and r.get('trade_date')==session]
        if len(rows)==1:return rows[0]  # normalized source candidate, NOT market admission
    except (OSError,ValueError,TypeError,KeyError,AttributeError,subprocess.SubprocessError,RecursionError):
        return None
    return None
