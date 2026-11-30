"""Three fixed jobs for the private ordinary receiver; no dispatch authority.

Only reserve/publish can write Git (the native quiet runner supplies auth).
Only issuer sees the vendor and signer keys, and its token is read-only.
Workflow outputs contain two Git OIDs and a control commitment only in the
private run. The exact source package travels as one signed private artifact.
"""
import base64
from datetime import timedelta, timezone
from hmac import compare_digest
import os
from pathlib import Path
import subprocess
import tempfile

from scripts import hosted_eodhd_attempt_ledger as L
from scripts import ordinary_retained_close as W
from scripts import ordinary_retained_handoff as H
from scripts import ordinary_retained_producer as O
from scripts import private_eodhd_fallback_intake as I
from scripts import retained_price_only_slots as S
from scripts import retained_price_only_source_policy as P
from scripts import retained_price_only_source_trust as T
from scripts.reviewed_equity_calendar import previous_eligible_eod_session, scheduled_close
from scripts.secondary_daily_adapter import normalize_eodhd_regular_ohlc_candidate

SOURCE=W.SOURCE
BUNDLE_DOMAIN=b'ORDINARY-RETAINED-PRIVATE-BUNDLE-V1\0'


def job_commitment(*,run,compute,main,day,target,slot,budget):
    S.need(H.NUMBER.fullmatch(run) and all(S.oid(x) for x in (compute,main,slot,budget)))
    return S.sha(b'ORDINARY-RETAINED-PRIVATE-JOBS-V1\0'+S.encode(
        [run,compute,main,S.day(day),S.day(target),slot,budget]))


class Jobs:
    def __init__(self,compute,repo,event,pin,private_run,*,clock=I._utc_now,verify_run=H.verify_public_run,
                 catchup_workflow_id=None,read_control=None,actions_request=H.request_github):
        self.compute,self.repo,self.clock,self.pin=compute,repo,clock,pin
        self.catchup=catchup_workflow_id is not None
        if not self.catchup:
            self.binding=H.bind_receiver(repo,event,pin,clock(),verify_run=verify_run)
        else:
            from scripts import ordinary_eod_v2_handoff as V2
            if read_control is None:
                from scripts.ordinary_eod_pre_catchup import _read_control
                read_control=lambda sha,path:_read_control(compute,sha,path)
            self.binding=V2.bind_receiver(repo,event,pin,clock(),registered_workflow_id=catchup_workflow_id,
                                          read_control=read_control,request=actions_request)
        S.need(self.binding is not None and S.val(compute,'rev-parse','HEAD')==pin)
        self.base=self.binding['primary_commit']
        self.head=self.binding['store_head']
        self.day=self.binding['accounting_day']
        self.target=previous_eligible_eod_session(self.day)
        self.utc=clock().astimezone(timezone.utc).date().isoformat()
        self.private_run=private_run
        S.need(H.NUMBER.fullmatch(private_run))
        now=clock()
        self.trust=S.read(compute,pin,T.TRUST_PATH)
        grants=[g for g in S.parse(self.trust)['keys'] if g.get('use')==T.SCHEDULED_USE]
        S.need(len(grants)==1)
        self.grant=g=grants[0]
        S.need(g['allowed_source_ids']==[SOURCE] and S.stamp(g['not_before'])<=now<S.stamp(g['not_after']))
        self.identity=g['allowed_identity']
        self.symbol=self.identity['symbol']
        if self.catchup:
            S.need(self.symbol=='IWM' and self.identity['mic']=='ARCX' and self.identity['currency']=='USD' and
                   self.identity['asset_class']=='etf' and self.identity['session']=='regular' and
                   self.identity['basis']==S.AS_TRADED)
        self.provider=self.symbol+'.US'
        self.scope=self.identity|{'trade_date':self.target}
        self.ref=W.source_ref(pin,self.identity,self.target)
        self.profiles=P.load_policy(S.read(compute,pin,P.POLICY_PATH))
        self.profile=P.select(self.profiles,{SOURCE:W.URL},now=now)[SOURCE]
        S.need(self.profile['license_sha256']!=g['allowed_license_sha256'])
        self.mapping=W.operating_listing(compute,pin,self.identity,g['listing_isin'],self.target)
        spec=[r for r in S.parse(S.read(compute,pin,'config/collection-universe.json'))['daily_series']
              if r['symbol']==self.symbol and r['asset_class']==self.identity['asset_class']]
        S.need(len(spec)==1)
        self.universe={self.symbol:(self.identity['asset_class'],spec[0].get('ticker_effective_at'))}
        self.protected=W.gap_paths(self.symbol,self.scope)
        S.need(self.same_head(self.head))
        self.native_state=I.ordinary_final_gap_states(repo,self.head,self.target,universe=self.universe).get(self.symbol)
        S.need(self.native_state in ('native_already_qualified','verified_exact_target_gap'))
        self.slot_scope=L._normalize_scope(dict(provider=SOURCE,provider_symbol=self.provider,
                                                 trade_date=self.target,session='regular'))
        self.slot_ref=L.ATTEMPT_PREFIX+self.slot_scope
        self.budget_ref=L.BUDGET_PREFIX+self.utc
        graph=S.val(repo,'rev-list','--parents','-n1',self.base).split()
        S.need(len(graph)==2 and graph[0]==self.base)
        self.prior=graph[1]

    def same_head(self,head):
        return H.same_publication_at_head(self.repo,self.binding,head,self.protected)

    def current(self,head=None):
        now=self.clock()
        head=self.head if head is None else head
        return (I._readback(self.repo,head) and H._day(now)==self.day
                and now.astimezone(timezone.utc).date().isoformat()==self.utc
                and S.stamp(self.grant['not_before'])<=now<S.stamp(self.grant['not_after'])
                and P.select(self.profiles,{SOURCE:W.URL},now=now)[SOURCE]==self.profile)

    def commitment(self,slot,budget):
        return job_commitment(run=self.private_run,compute=self.pin,main=self.base,day=self.day,
                              target=self.target,slot=slot,budget=budget)

    def require_gap(self):
        S.need(self.native_state=='verified_exact_target_gap')

    def reserve(self):
        S.need(self.current())
        if self.native_state=='native_already_qualified':
            return {'route':'primary_present'}
        self.require_gap()
        if S.remote(self.repo,self.ref) is not None:
            S.need(S.remote(self.repo,self.slot_ref) is None)
            return dict(route='retained',slot=S.ZERO,budget=S.ZERO,commitment=self.commitment(S.ZERO,S.ZERO))
        S.need(self.mapping is not None)
        attempt=L.prepare(self.repo,self.utc,self.target,self.provider,L.MAX_DAILY)
        S.need(isinstance(attempt,L.Reservation) and L.confirm_reservation(self.repo,attempt,before_push=self.current))
        return dict(route='acquire',slot=attempt.claim,budget=attempt.next_budget,
                    commitment=self.commitment(attempt.claim,attempt.next_budget))

    def proof_of_reservation(self,slot,budget,commitment):
        self.require_gap()
        S.need(compare_digest(commitment,self.commitment(slot,budget)) and
               S.remote(self.repo,self.slot_ref)==slot and S.remote(self.repo,self.budget_ref)==budget)
        for oid in (slot,budget):
            S.git(self.repo,'fetch','-q','--no-tags','origin',oid)
        L._validated_attempt(self.repo,slot,self.utc,self.slot_scope)
        _,record=L._ledger_head(self.repo,budget,self.utc)
        S.need(record['last_slot']==self.slot_scope and 1<=L._verified_count(self.repo,budget,self.utc)<=L.MAX_DAILY)
        S.need(S.remote(self.repo,self.slot_ref)==slot and S.remote(self.repo,self.budget_ref)==budget)

    def sign(self,slot,budget,commitment,*,token,sign,allow_existing_extra=False,
             usage=O.account_meter,fetch=I.request_daily):
        self.proof_of_reservation(slot,budget,commitment)
        S.need(self.mapping is not None)
        S.need(self.current() and O.available(usage(token),self.utc,allow_existing_extra=allow_existing_extra)>0)
        S.need(S.remote(self.repo,self.slot_ref)==slot and S.remote(self.repo,self.budget_ref)==budget and self.current())
        raw=fetch(self.provider,self.target,token)
        parsed=normalize_eodhd_regular_ohlc_candidate(raw,requested_provider_symbol=self.provider,trade_date=self.target)
        S.need(self.current())
        now=self.clock()
        end=min(now+timedelta(minutes=15),S.stamp(self.grant['not_after']))
        S.need(now<end)
        stamp=lambda t:t.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        when=stamp(now)
        scalar=parsed['ohlc']['close']
        close=scheduled_close(self.target)
        path=S.evidence_path(self.scope,SOURCE,scheduled=True)
        raw_path='reconciliation-evidence/ordinary-daily-close.json'
        enc=lambda data:base64.b64encode(data).decode('ascii')
        evidence=S.encode(self.scope|dict(schema_version=2,kind='licensed_regular_daily_price_observation',
            scheduled_close_et=close,close_decimal=scalar,source_id=SOURCE,url=W.URL,observed_at=when,
            source_basis=S.AS_TRADED_SOURCE_BASIS))
        retained=S.encode(self.scope|dict(schema_version=2,kind=P.LICENSED,scheduled_close_et=close,
            close_decimal=scalar,provider_identity='eodhd',provider_symbol=self.provider,body_base64=enc(raw),
            reviewed_listing_mapping=self.mapping))
        proof=S.encode(dict(schema_version=1,kind='qualified_vendor_observations',status='independently_approved_price_only',
            issuer=self.grant['issuer'],compute_sha=self.pin,
            approved_slots=[S.slot_key(self.scope,scheduled=True).rsplit('/',1)[-1]],issued_at=when,expires_at=stamp(end),
            observations=[dict(trade_date=self.target,source_id=SOURCE,observation_sha256=S.sha(evidence),
                               raw_path=raw_path,raw_blob=S.blob(retained),raw_sha256=S.sha(retained),
                               license_sha256=self.grant['allowed_license_sha256'])]))
        signature=sign(T.DOMAIN+proof)
        core=dict(commitment=commitment,proof=enc(proof),signature=enc(signature),
                  evidence=enc(evidence),retained=enc(retained))
        return S.encode(core|{'attestation':enc(sign(BUNDLE_DOMAIN+S.encode(core)))})

    def publish(self,route,slot,budget,commitment,bundle=None):
        self.require_gap()
        self_route=(route=='retained')
        S.need(compare_digest(commitment,self.commitment(slot,budget)) and self.current())
        if self_route:
            S.need(slot==budget==S.ZERO and bundle is None and S.remote(self.repo,self.slot_ref) is None)
        else:
            S.need(route=='acquire' and type(bundle) is bytes and 0<len(bundle)<=65536)
            self.proof_of_reservation(slot,budget,commitment)
            package=S.parse(bundle)
            S.need(set(package)=={'commitment','proof','signature','evidence','retained','attestation'}
                   and package['commitment']==commitment)
            attestation=base64.b64decode(package.pop('attestation'),validate=True)
            verify_bundle(self.grant['public_key_der'],BUNDLE_DOMAIN+S.encode(package),attestation)
            signed,sig,obs,raw=(base64.b64decode(package[k],validate=True) for k in ('proof','signature','evidence','retained'))
            fields=S.parse(signed)
            locator=fields['observations'][0]['raw_path']
            S.need(locator=='reconciliation-evidence/ordinary-daily-close.json')
            evidence=S.evidence_path(self.scope,SOURCE,scheduled=True)
            fact=S.parse(obs)
            row=self.scope|dict(schema_version=2,scheduled_close_et=scheduled_close(self.target),
                kind='admitted_regular_daily_price_backup',purpose='prior_session_close_only',native_provider_receipt=False,
                admitted_at=fields['issued_at'],close_decimal=fact['close_decimal'],evidence=[dict(
                source_id=SOURCE,path=evidence,blob_sha=S.blob(obs),sha256=S.sha(obs))])
            S.need(S.remote(self.repo,self.ref) is None)
            source=S._commit(self.repo,self.head,{W.SOURCE_PROOF:signed,W.SOURCE_SIGNATURE:sig,evidence:obs,locator:raw})
            W.D._verify_source_bytes(self.repo,source,signed,sig,
                (dict(record=row,observations={evidence:obs.decode('utf-8')}),),
                self.trust,self.pin,{SOURCE:self.profile},scheduled=True,scheduled_listing=self.mapping,
                now=self.clock())
            # Create-only custody ref for signed bytes. An uncertain response
            # stops before any canonical publication and is never resent.
            S.need(self.current())
            ack=S.git(self.repo,'push','--porcelain','--atomic',f'--force-with-lease={self.ref}:{S.ZERO}',
                      'origin',f'{source}:{self.ref}').stdout.decode('ascii')
            statuses=[line for line in ack.splitlines() if '\t' in line]
            S.need(len(statuses)==1 and statuses[0].startswith('*\t') and
                   statuses[0].split('\t')[1].split(':',1)[1]==self.ref and S.remote(self.repo,self.ref)==source)
        # We have not attempted the canonical push. A new, unchanged,
        # durably tagged descendant can be used once, before the first call.
        # After the native publisher starts, a disputed ACK is never replayed.
        next_head=H.tagged_main(self.repo)
        S.need(self.same_head(next_head) and self.current(next_head))
        return W.publish_after_primary(self.compute,self.repo,self.pin,self.day,self.binding['run_id'],
                         self.binding['publication'],self.binding['manifest'],self.prior,
                         same_invocation=lambda:self.current(next_head),
                         publication_head=next_head,
                         catchup_origin=(self.binding['origin'] if self.catchup else None))


def verify_bundle(public_encoded,data,signature):
    S.need(len(signature)==64)
    with tempfile.TemporaryDirectory() as work:
        pub,proof,sig=(Path(work)/name for name in ('public.der','bundle','signature'))
        pub.write_bytes(base64.b64decode(public_encoded,validate=True));proof.write_bytes(data);sig.write_bytes(signature)
        S.need(subprocess.run([T.OPENSSL,'pkeyutl','-verify','-keyform','DER','-pubin','-inkey',str(pub),
              '-rawin','-in',str(proof),'-sigfile',str(sig)],capture_output=True,timeout=10,
              env={'PATH':'/usr/bin:/bin','LC_ALL':'C'}).returncode==0)

def private_signer(encoded,public_encoded,*,openssl='/usr/bin/openssl'):
    """Match the secret to the release public key before any request."""
    key=base64.b64decode(encoded,validate=True)
    S.need(len(key)==48 and key.startswith(bytes.fromhex('302e020100300506032b657004220420')))
    def run(args):
        return subprocess.run([openssl,*args],check=True,capture_output=True,timeout=10,
                              env={'PATH':'/usr/bin:/bin','LC_ALL':'C'}).stdout
    with tempfile.TemporaryDirectory() as work:
        key_file=Path(work)/'secret.der'
        key_file.write_bytes(key)
        S.need(run(['pkey','-inform','DER','-in',str(key_file),'-pubout','-outform','DER'])
               ==base64.b64decode(public_encoded,validate=True))
    def sign(data):
        with tempfile.TemporaryDirectory() as work:
            files=Path(work)
            (files/'secret.der').write_bytes(key)
            (files/'proof').write_bytes(data)
            return run(['pkeyutl','-sign','-keyform','DER','-inkey',str(files/'secret.der'),
                        '-rawin','-in',str(files/'proof')])
    return sign


def main(role,env):
    os.umask(0o077)
    signing_key=env.pop('ORDINARY_RETAINED_SIGNING_KEY_DER',None)
    vendor_key=env.pop('EODHD_ORDINARY_BACKUP_API_KEY',None)
    catchup_workflow_id=None
    if env.get('ORDINARY_RETAINED_DISPATCH_ACTION')=='ordinary-eod-pre-catchup-v2':
        from scripts import ordinary_eod_v2_handoff as V2
        compute,repo,event,pin,catchup_workflow_id=V2.receiver_dispatch(env)
        S.need(catchup_workflow_id is not None)
    else:
        compute,repo,event,pin=H.runtime_event(env)
    S.need(env.get('ORDINARY_RETAINED_ACQUISITION_ENABLED')=='true')
    # No dispatch values are shell arguments. Internal job outputs are
    # validated in the native CLI against the exact scheduled Store readback.
    jobs=Jobs(compute,repo,event,pin,env['GITHUB_RUN_ID'],catchup_workflow_id=catchup_workflow_id)
    if role=='reserve':
        result=jobs.reserve()
        with Path(env['GITHUB_OUTPUT']).open('a',encoding='ascii') as out:
            out.writelines(f'{k}={v}\n' for k,v in result.items())
        return
    jobs.require_gap()
    scope=(env['RETAINED_SLOT'],env['RETAINED_BUDGET'],env['RETAINED_COMMITMENT'])
    output=Path(env['RUNNER_TEMP'])/'retained-proof'/'proof.json'
    if role=='issuer':
        sign=private_signer(signing_key,jobs.grant['public_key_der'])
        token=vendor_key
        data=jobs.sign(*scope,token=token,sign=sign,
                       allow_existing_extra=env.get('ORDINARY_RETAINED_EXISTING_EXTRA_APPROVED')=='true')
        output.parent.mkdir(mode=0o700)
        with output.open('xb') as stream:
            stream.write(data)
    elif role=='publish':
        route=env['RETAINED_ROUTE']
        data=output.read_bytes() if route=='acquire' and output.is_file() and not output.is_symlink() and output.stat().st_size<=65536 else None
        S.need(jobs.publish(route,*scope,bundle=data) in ('published','already_retained'))
    else:
        S.need(False)


if __name__=='__main__':
    import sys
    try:
        S.need(len(sys.argv)==2)
        main(sys.argv[1],os.environ)
    except Exception:
        raise SystemExit(2) from None
