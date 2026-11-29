from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import retained_price_only_slots as git


class HostedEodhdAttemptLedger(TestCase):
    def test_two_independent_runners_and_unknown_request(self):
        from scripts import hosted_eodhd_attempt_ledger as L
        with TemporaryDirectory() as work:
            d=Path(work).resolve()
            r,s=(d/x for x in ('remote','seed'))
            r.mkdir(); s.mkdir()
            git.val(r,'init','--bare','-qb','main')
            git.val(s,'init','-qb','main')
            git.val(s,'commit','-qm','fixture','--allow-empty')
            main=git.val(s,'rev-parse','HEAD')
            git.val(s,'push','-q',str(r),'HEAD:main')
            a,b=(d/x for x in ('runner-a','runner-b'))
            for host in (a,b):
                git.val(d,'clone','-q','--no-hardlinks',str(r),str(host))
            day='2026-11-30'
            market='2026-11-27'
            first=L.prepare(a,day,market,'SPY.US',10)
            stale=L.prepare(b,day,market,'QQQ.US',10)
            self.assertNotEqual(first.next_budget,stale.next_budget)
            self.assertTrue(L.confirm_reservation(a,first,before_push=lambda:True))
            self.assertFalse(L.confirm_reservation(a,first,before_push=lambda:True))
            self.assertEqual(L.prepare(b,'2026-12-01',market,'SPY.US',10),'already_claimed')
            self.assertEqual(L.prepare(b,day,market,'IVV.US',1),'budget_unavailable')
            self.assertEqual(L.HostedLedger(b,before_push=lambda:True).precheck(
                '2026-12-01',market,'SPY',10),'already_attempted')
            self.assertFalse(L.confirm_reservation(b,stale,before_push=lambda:True))
            self.assertIsNone(git.remote(a,stale.slot_ref))
            self.assertIsNone(git.remote(a,L.BUDGET_PREFIX+'2026-12-01'))
            for symbol in ('QQQ.US','IVV.US','DIA.US'):
                plan=L.prepare(b,day,market,symbol,10)
                self.assertTrue(L.confirm_reservation(b,plan,before_push=lambda:True))
            self.assertEqual(L.prepare(a,day,market,'IWM.US',10),'budget_unavailable')
            self.assertEqual(L.prepare(a,'2026-12-01',market,'IWM.US',0),'budget_unavailable')
            held=L.prepare(a,'2026-12-01',market,'IWM.US',1)
            self.assertFalse(L.confirm_reservation(a,held,before_push=lambda:False))
            self.assertIsNone(git.remote(b,held.slot_ref))
            # A shape-valid regression must never reopen the same allowance.
            import json
            remote_budget=git.remote(a,L.BUDGET_PREFIX+day)
            git.git(a,'fetch','-q','--no-tags','origin',remote_budget)
            previous=json.loads(git.read(a,remote_budget,'ledger.json'))
            regressed=git._commit(a,remote_budget,{'ledger.json':git.encode(previous|{'count':1})})
            git.val(a,'push',f'--force-with-lease={L.BUDGET_PREFIX+day}:{remote_budget}',
                    'origin',f'{regressed}:{L.BUDGET_PREFIX+day}')
            self.assertEqual(L.prepare(b,day,market,'IWM.US',10),'budget_unverified')
            fabricated=git._commit(a,None,{'ledger.json':git.encode(dict(schema_version=1,
                utc_day='2026-12-01',count=1,last_slot='e'*64))})
            git.val(a,'push','origin',f'{fabricated}:{L.BUDGET_PREFIX}2026-12-01')
            self.assertEqual(L.prepare(b,'2026-12-01',market,'IWM.US',10),'budget_unverified')
            self.assertEqual(git.val(r,'rev-parse','main'),main)
            self.assertEqual(git.val(r,'tag','--list'),'')
