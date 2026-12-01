"""Bounded deterministic decisions at 07:25; no network or Store writes."""
from datetime import datetime
from scripts.private_writer_single_request import choose_ordinary_schedule_boundary, ordinary_schedule_boundary_bytes

from scripts import retained_price_only_slots as S

DAY = '2026-11-30'
def now(clock, day=DAY):
    return datetime.fromisoformat(day+'T'+clock)
def run():
    assert choose_ordinary_schedule_boundary(DAY, now('12:24:59+00:00')) == 'started'
    assert choose_ordinary_schedule_boundary(DAY, now('12:25:00+00:00')) == 'expired_before_request'
    assert choose_ordinary_schedule_boundary(DAY, now('12:04:59+00:00')) is None
    assert choose_ordinary_schedule_boundary(DAY, now('12:25:00+00:00',day='2026-12-01')) is None
    assert choose_ordinary_schedule_boundary(DAY, now('12:25:00')) is None
    assert choose_ordinary_schedule_boundary('2026-07-06', now('11:24:59+00:00',day='2026-07-06')) == 'started'
    assert choose_ordinary_schedule_boundary('2026-07-06', now('11:25:00+00:00',day='2026-07-06')) == 'expired_before_request'

    record = dict(schema_version=1, identity=dict(route='ordinary-eod-occurrence',
        request_day=DAY,request_id='previous-session'),payload_sha='a'*40,run_id='902',
        ordinary_occurrence=dict(entrypoint='schedule',target_session='2026-11-27'))
    args=dict(accounting_day=DAY,run_id='902',payload_sha='a'*40,parent='b'*40)
    boundary=ordinary_schedule_boundary_bytes(S.encode(record),observed=now('12:25:00+00:00'),**args)
    assert S.parse(boundary)==dict(schema_version=1,phase='expired_before_request',
        original_claim='b'*40,original_request_blob=S.blob(S.encode(record)),
        checked_at_utc='2026-11-30T12:25:00Z')
    for wrong in (record | {'run_id':'903'}, record | {'payload_sha':'c'*40},
                   record | {'ordinary_occurrence':{'entrypoint':'pre_sibling','target_session':'2026-11-27'}},
                   record | {'ordinary_occurrence':{'entrypoint':'schedule','target_session':'2026-11-25'}}):
        assert ordinary_schedule_boundary_bytes(S.encode(wrong),observed=now('12:25:00+00:00'),**args) is None
    assert ordinary_schedule_boundary_bytes(S.encode(record)+b' ',observed=now('12:25:00+00:00'),**args) is None

def test_ordinary_eod_handoff_state():
    run()


if __name__ == '__main__':
    run()
    print('PASS: 7 NY-clock cases including DST and rollover')
