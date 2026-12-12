"""Execute the exact scheduled invocation step with a synthetic clock and pins."""
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]


class ScheduledCloseInvocationTests(unittest.TestCase):
    def resolve(self, raw_time, cron, *, event='schedule', manual_date='', extra_env=None):
        workflow = yaml.safe_load(
            (ROOT / '.github/workflows/market-data-collector-runtime.yml').read_text()
        )
        step = next(s for s in workflow['jobs']['collect']['steps'] if s.get('id') == 'invocation')
        fixed_time = datetime.fromisoformat(raw_time)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return fixed_time.astimezone(tz) if tz else fixed_time.replace(tzinfo=None)

        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            output = directory / 'outputs'
            pin = directory / 'market-data-store-input-sha'
            env = dict(EVENT_NAME=event, EVENT_SCHEDULE=cron,
                       MANUAL_MODE='close', MANUAL_TRADE_DATE=manual_date,
                       GITHUB_OUTPUT=str(output), RUNNER_TEMP=name)
            env.update(extra_env or {})
            with patch.dict(os.environ, env, clear=True), patch('datetime.datetime', Clock), \
                    patch.object(subprocess, 'check_output', side_effect=['a'*40, 'b'*40]), \
                    patch('builtins.print') as printed:
                failure = None
                try:
                    exec(compile(step['run'], 'collector invocation', 'exec'), {})
                except SystemExit as exc:
                    failure = exc.code
            values = dict(line.split('=', 1) for line in output.read_text().splitlines()) if output.exists() else {}
            record = json.loads(printed.call_args.args[0]) if printed.called else None
            return failure, values, pin.exists(), record

    def test_verified_utc_close_transport_uses_owned_nominal_and_date(self):
        from scripts.close_utc_clock import UTC_ALIASES
        assert len(UTC_ALIASES) == 8
        for day,hours,offset in (('2026-12-02','21','05'), ('2026-07-15','20','04')):
            for minute, mode in ((6,'close'),(21,'close_retry'),(36,'close_retry'),(51,'close_final')):
                raw=f'{minute} {hours} * * 1-5'
                stamp=f'{day}T{hours}:{minute:02d}:01+00:00'
                scope=dict(VERIFIED_CLOSE_UTC_TRANSPORT='true',CLOSE_UTC_SCOPE_ET_DATE=day, CLOSE_RETRY_CUTOVER=day+'@'+'a'*40)
                failure,outputs,pin,record=self.resolve(stamp,raw,extra_env=scope)
                self.assertEqual((failure,outputs.get('mode'),outputs.get('trade_date'),pin),(None,mode,day,True))
                self.assertEqual(record['schedule_delivery_observation']['nominal_et_at_resolved_trade_date'],
                                 f'{day}T16:{minute:02d}:00-{offset}:00')
                self.assertEqual(self.resolve(stamp,raw)[0],'UNAUTHENTICATED_CLOSE_UTC_TRANSPORT')
                self.assertEqual(self.resolve(stamp,raw,extra_env=scope|{'CLOSE_UTC_SCOPE_ET_DATE':'2026-11-30'})[0],
                                 'CLOSE_UTC_AUTHENTICATED_DATE_EXPIRED')
                self.assertEqual(self.resolve(stamp,raw,extra_env=scope|{'CLOSE_RETRY_CUTOVER':''})[0],
                                 'CLOSE_UTC_REQUIRES_ENROLLED_SYMBOL_PERMIT')
                from datetime import timedelta
                after_utc_midnight=(datetime.fromisoformat(day+'T00:10:00+00:00')+timedelta(days=1)).isoformat()
                failure,outputs,pin,_=self.resolve(after_utc_midnight,raw,extra_env=scope)
                self.assertEqual((failure,outputs.get('mode'),outputs.get('trade_date'),pin),(None,mode,day,True))


    def test_actual_cross_midnight_is_not_assigned_to_today_or_yesterday(self):
        failure, outputs, pin, record = self.resolve('2026-11-24T00:11:29.609769-05:00', '6 16 * * 1-5')
        self.assertEqual(failure, 'SCHEDULED_CLOSE_BEFORE_INFERRED_NOMINAL')
        self.assertFalse(outputs)
        self.assertFalse(pin)
        self.assertIsNone(record["resolved_trade_date"])

    def test_observed_cross_date_retries_are_reported_without_assigning_a_session(self):
        for stamp, cron, delta in [
            ("2026-12-01T09:56:47+00:00", "21 16 * * 1-5", -41053),
            ("2026-12-01T10:07:47+00:00", "36 16 * * 1-5", -41293),
        ]:
            with self.subTest(cron=cron):
                failure, outputs, pin, record = self.resolve(stamp, cron)
                self.assertEqual((failure, outputs, pin),
                                 ("SCHEDULED_CLOSE_BEFORE_INFERRED_NOMINAL", {}, False))
                self.assertEqual(record["status"], "before_inferred_nominal")
                self.assertEqual(record["mode"], "close_retry")
                self.assertIsNone(record["resolved_trade_date"])
                self.assertEqual(record["recovery"], "verify_store_gap_and_dispatch_explicit_trade_date")
                obs = record["schedule_delivery_observation"]
                self.assertEqual(obs["signed_nominal_to_invocation_observed_seconds"], delta)
                self.assertIsNone(obs["nominal_to_invocation_observed_seconds"])

    def test_delayed_evening_probe_cannot_write_a_morning_sample_for_wrong_session(self):
        failure, outputs, pin, record = self.resolve(
            "2026-12-01T10:12:41+00:00", "45 16 * * 1-5")
        self.assertEqual((failure, outputs, pin),
                         ("SCHEDULED_CLOSE_BEFORE_INFERRED_NOMINAL", {}, False))
        self.assertEqual(record["mode"], "nasdaq_extended_probe")
        self.assertIsNone(record["resolved_trade_date"])
        self.assertEqual(record["recovery"], "verify_intended_probe_slot_before_recovery")

    def test_evening_probe_at_slot_and_morning_probe_are_unchanged(self):
        for at, cron in (("16:45:00", "45 16 * * 1-5"), ("07:10:00", "10 7 * * 1-5")):
            with self.subTest(cron=cron):
                failure, outputs, pin, _ = self.resolve("2026-12-01T" + at + "-05:00", cron)
                self.assertEqual((failure, outputs["mode"], outputs["trade_date"], pin),
                                 (None, "nasdaq_extended_probe", "2026-12-01", True))

    def test_morning_shadow_stops_outside_its_premarket_only_window(self):
        for stamp in (
            '2026-12-12T00:46:19.360980-05:00',  # Actual hosted invocation.
            '2026-12-12T07:10:00-05:00',         # Weekend at the nominal clock.
            '2026-12-11T04:14:59-05:00',
            '2026-07-15T13:30:00+00:00',         # 09:30 EDT.
            '2026-12-11T16:45:00-05:00',         # Evening belongs to its own alias.
        ):
            with self.subTest(stamp=stamp):
                failure, outputs, pin, record = self.resolve(stamp, '10 7 * * 1-5')
                self.assertEqual((failure, outputs, pin),
                                 ('SCHEDULED_MORNING_PROBE_OUTSIDE_PREMARKET', {}, False))
                self.assertEqual(record['status'], 'outside_morning_probe_premarket')
                self.assertIsNone(record['resolved_trade_date'])
                obs = record['schedule_delivery_observation']
                self.assertIsNone(obs['nominal_to_invocation_observed_seconds'])
                self.assertIsNone(obs['late_more_than_two_minutes'])

    def test_morning_shadow_preserves_weekday_premarket_and_manual_probe(self):
        for stamp in (
            '2026-12-11T04:15:00-05:00',
            '2026-07-15T11:10:00+00:00',
            '2026-12-11T09:29:59-05:00',
        ):
            with self.subTest(stamp=stamp):
                failure, outputs, pin, _ = self.resolve(stamp, '10 7 * * 1-5')
                self.assertEqual((failure, outputs['mode'], pin),
                                 (None, 'nasdaq_extended_probe', True))
        failure, outputs, pin, record = self.resolve(
            '2026-12-12T00:46:19-05:00', '', event='workflow_dispatch',
            extra_env={'MANUAL_MODE': 'nasdaq_extended_probe'})
        self.assertEqual((failure, outputs['mode'], pin), (None, 'nasdaq_extended_probe', True))
        self.assertIsNone(record['schedule_delivery_observation'])

    def test_initial_retry_and_final_each_require_own_nominal_minute(self):
        cases = [('6', 'close'), ('21', 'close_retry'), ('36', 'close_retry'), ('51', 'close_final')]
        for minute, mode in cases:
            with self.subTest(minute=minute):
                cron = f'{minute} 16 * * 1-5'
                at = f'2026-11-24T16:{int(minute):02}:00-05:00'
                before = f'2026-11-24T16:{int(minute)-1:02}:59-05:00'
                failure, outputs, pin, _ = self.resolve(before, cron)
                self.assertEqual((failure, outputs, pin), ('SCHEDULED_CLOSE_BEFORE_INFERRED_NOMINAL', {}, False))
                failure, outputs, pin, record = self.resolve(at, cron)
                self.assertIsNone(failure)
                self.assertEqual((outputs['mode'], outputs['trade_date'], pin), (mode, '2026-11-24', True))
                self.assertEqual(record['schedule_delivery_observation']['nominal_to_invocation_observed_seconds'], 0)

    def test_summer_new_york_cutoff_and_late_telemetry_keep_existing_semantics(self):
        ok = self.resolve('2026-07-15T20:09:01+00:00', '6 16 * * 1-5')
        self.assertIsNone(ok[0])
        self.assertEqual(ok[1]['trade_date'], '2026-07-15')
        observation = ok[3]['schedule_delivery_observation']
        self.assertEqual(observation['nominal_et_at_resolved_trade_date'], '2026-07-15T16:06:00-04:00')
        self.assertEqual(observation['nominal_to_invocation_observed_seconds'], 181)
        self.assertTrue(observation['late_more_than_two_minutes'])

    def test_midnight_open_schedules_report_sign_and_stop_before_authorizing_collection(self):
        for stamp, cron, mode, delta in [
            ('2026-12-01T00:19:43-05:00', '55 9 * * 1-5', 'open_30m', -34517),
            ('2026-12-01T00:54:09-05:00', '25 10 * * 1-5', 'open_60m', -34251),
        ]:
            with self.subTest(mode=mode):
                failure, outputs, pin, record = self.resolve(stamp, cron)
                self.assertEqual(failure, 'SCHEDULED_OPEN_BEFORE_INFERRED_NOMINAL')
                self.assertFalse(outputs)
                self.assertFalse(pin)
                self.assertEqual(record['status'], 'before_inferred_nominal')
                self.assertEqual(record['mode'], mode)
                self.assertIsNone(record['resolved_trade_date'])
                obs = record['schedule_delivery_observation']
                self.assertEqual(obs['signed_nominal_to_invocation_observed_seconds'], delta)
                self.assertIsNone(obs['nominal_to_invocation_observed_seconds'])
                self.assertIsNone(obs['late_more_than_two_minutes'])

    def test_open_cron_can_prewarm_at_nominal_and_normal_observations_stay_valid(self):
        for stamp, cron, mode in [
            ('2026-12-01T09:40:00-05:00', '40 9 * * 1-5', 'open_15m'),
            ('2026-12-01T09:55:00-05:00', '55 9 * * 1-5', 'open_30m'),
            ('2026-07-15T14:25:00+00:00', '25 10 * * 1-5', 'open_60m'),
        ]:
            with self.subTest(mode=mode):
                failure, outputs, pin, record = self.resolve(stamp, cron)
                self.assertIsNone(failure)
                self.assertEqual(outputs['mode'], mode)
                self.assertTrue(pin)
                obs = record['schedule_delivery_observation']
                self.assertEqual(obs['signed_nominal_to_invocation_observed_seconds'], 0)
                self.assertEqual(obs['nominal_to_invocation_observed_seconds'], 0)
                self.assertFalse(obs['late_more_than_two_minutes'])

    def test_scheduled_premarket_before_session_never_exposes_collection_inputs(self):
        for stamp, expected_delta in (
            ('2026-12-11T05:58:00+00:00', -22920),
            ('2026-07-15T07:59:59+00:00', -12001),
        ):
            with self.subTest(stamp=stamp):
                failure, outputs, pin, record = self.resolve(stamp, '20 7 * * 1-5')
                self.assertEqual(failure, 'SCHEDULED_PREMARKET_BEFORE_SESSION')
                self.assertFalse(outputs)
                self.assertFalse(pin)
                self.assertEqual(record['status'], 'before_premarket_session')
                self.assertIsNone(record['resolved_trade_date'])
                observation = record['schedule_delivery_observation']
                self.assertEqual(observation['signed_nominal_to_invocation_observed_seconds'], expected_delta)
                self.assertIsNone(observation['nominal_to_invocation_observed_seconds'])
                self.assertIsNone(observation['late_more_than_two_minutes'])

    def test_scheduled_premarket_valid_start_and_existing_late_path_are_unchanged(self):
        for stamp in ('2026-12-11T09:00:00+00:00', '2026-07-15T08:00:00+00:00',
                      '2026-12-11T12:20:00+00:00', '2026-12-11T22:18:44+00:00'):
            with self.subTest(stamp=stamp):
                failure, outputs, pin, _ = self.resolve(stamp, '20 7 * * 1-5')
                self.assertIsNone(failure)
                self.assertEqual(outputs['mode'], 'premarket')
                self.assertTrue(pin)

    def test_non_close_schedule_and_explicit_manual_previous_date_unchanged(self):
        early = '2026-11-24T00:11:29-05:00'
        chosen = self.resolve(early, '', event='workflow_dispatch', manual_date='2026-11-23')
        self.assertEqual((chosen[0], chosen[1]['mode'], chosen[1]['trade_date']), (None, 'close', '2026-11-23'))
        self.assertIsNone(chosen[3]['schedule_delivery_observation'])
