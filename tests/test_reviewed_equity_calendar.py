import unittest
from unittest.mock import patch
from reviewed_equity_calendar import missing_repair_sessions, scheduled_close
import reviewed_equity_calendar as calendar


class ReviewedEquityCalendar(unittest.TestCase):
    def test_thanksgiving_uses_last_actual_session(self):
        sessions = missing_repair_sessions('2026-11-27')
        self.assertIn('2026-11-25', sessions)
        self.assertNotIn('2026-11-26', sessions)
        self.assertNotIn('2026-11-27', sessions)
        self.assertEqual(scheduled_close('2026-11-27'), '13:00')
        self.assertIsNone(scheduled_close('2026-11-26'))

    def test_cross_year_without_approved_current_calendar_cannot_fill_dates(self):
        self.assertEqual(missing_repair_sessions('2028-01-04'), frozenset())

    def test_cross_year_requires_each_prior_calendar_without_guessing(self):
        sessions = missing_repair_sessions('2027-01-05')
        self.assertIn('2026-12-29', sessions)
        self.assertIn('2027-01-04', sessions)
        self.assertNotIn('2026-12-25', sessions)
        self.assertNotIn('2027-01-01', sessions)
        self.assertNotIn('2026-09-25', sessions)
        self.assertNotIn('2027-01-05', sessions)
        original = calendar._load
        def no_prior(day):
            if day.startswith('2026'):
                raise FileNotFoundError('missing reviewed prior year')
            return original(day)
        with patch.object(calendar, '_load', side_effect=no_prior):
            self.assertEqual(missing_repair_sessions('2027-01-05'), {'2027-01-04'})
            self.assertEqual(missing_repair_sessions('2028-01-04'), frozenset())

    def test_weekends_and_holidays_are_not_admitted(self):
        scope = missing_repair_sessions('2026-07-07')
        self.assertNotIn('2026-07-03', scope)
        self.assertNotIn('2026-07-04', scope)
        self.assertIn('2026-07-06', scope)

    def test_malformed_authority_does_not_admit_missing_dates(self):
        original = calendar._load
        with patch.object(calendar, '_load', side_effect=ValueError('bad data')):
            self.assertEqual(missing_repair_sessions('2026-11-27'), frozenset())
        self.assertIsNotNone(original('2026-11-27'))

    def test_verified_2027_and_absent_2028_calendar(self):
        self.assertEqual(scheduled_close('2027-11-26'), '13:00')
        self.assertIsNone(scheduled_close('2027-12-24'))
        self.assertEqual(scheduled_close('2027-12-31'), '16:00')
        self.assertEqual(missing_repair_sessions('2028-01-04'), frozenset())
        self.assertIsNone(scheduled_close('2028-01-04'))

    def test_close_window_uses_year_and_local_exchange_dst(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from close_session_window import candidate_close_window
        from reviewed_equity_calendar import scheduled_close
        for day, end, utc_hour in (
            ('2026-11-27', '13:00', 18),
            ('2026-12-24', '13:00', 18),
            ('2027-11-26', '13:00', 18),
            ('2027-03-12', '16:00', 21),
            ('2027-03-15', '16:00', 20),
            ('2027-11-05', '16:00', 20),
            ('2027-11-08', '16:00', 21),
        ):
            with self.subTest(day=day):
                window = candidate_close_window(day)
                self.assertEqual(window['end'], end)
                self.assertEqual(window['start'], '12:45' if end == '13:00' else '15:45')
                self.assertEqual(scheduled_close(day), end)
                et = datetime.fromisoformat(day+'T'+end).replace(tzinfo=ZoneInfo('America/New_York'))
                self.assertEqual(et.astimezone(ZoneInfo('UTC')).hour, utc_hour)
        with self.assertRaises(FileNotFoundError):
            candidate_close_window('2028-01-04')
