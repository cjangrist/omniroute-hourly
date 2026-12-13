"""Backup-dispatch decisions: quiet-window guard, failure retry, and fail-open."""
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('kick', Path(__file__).with_name('kick.py'))
kick = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kick)

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)
QUIET = 2.5
SHA = 'a' * 40


def run(created_minutes_ago, status='completed', conclusion='success'):
    created = NOW - timedelta(minutes=created_minutes_ago)
    return {'created_at': created.isoformat().replace('+00:00', 'Z'),
            'status': status, 'conclusion': conclusion}


def decide(latest_run, build_required=True, sha=SHA, error=None):
    return kick.dispatch_decision(latest_run, NOW, QUIET, build_required, sha, error)


class QuietWindowTests(unittest.TestCase):
    def test_recent_success_keeps_github_cron_primary(self):
        for age in [5, 90, 150]:
            with self.subTest(age=age):
                self.assertEqual(decide(run(age), True), (False, 'a recent run succeeded; GitHub cron is healthy'))

    def test_recent_success_wins_over_gate_failure(self):
        self.assertEqual(decide(run(10), None, error=RuntimeError('GHCR down'))[0], False)

    def test_in_progress_run_is_never_kicked(self):
        self.assertEqual(decide(run(3, status='in_progress'), True)[0], False)

    def test_quiet_window_boundary_is_inclusive(self):
        self.assertEqual(decide(run(QUIET * 60), True)[0], False)
        self.assertEqual(decide(run(QUIET * 60 + 1), True)[0], True)


class KickTriggerTests(unittest.TestCase):
    def test_recent_failure_retries(self):
        for conclusion in ['failure', 'cancelled', 'timed_out']:
            with self.subTest(conclusion=conclusion):
                dispatch, reason = decide(run(30, conclusion=conclusion), False)
                self.assertTrue(dispatch)
                self.assertIn(conclusion, reason)

    def test_new_upstream_commit_after_quiet_window_kicks(self):
        dispatch, reason = decide(run(4 * 60), True)
        self.assertTrue(dispatch)
        self.assertIn(SHA[:12], reason)

    def test_no_run_at_all_kicks_when_build_required(self):
        dispatch, reason = decide(None, True)
        self.assertTrue(dispatch)
        self.assertIn(SHA[:12], reason)

    def test_current_snapshot_with_no_recent_run_stays_silent(self):
        self.assertEqual(decide(run(8 * 60), False), (False, 'published snapshot already matches upstream; nothing to kick'))

    def test_gate_error_fails_open_when_quiet(self):
        dispatch, reason = decide(run(8 * 60), None, error=RuntimeError('rate limit'))
        self.assertTrue(dispatch)
        self.assertIn('fail-open', reason)

    def test_truncated_upstream_sha_is_not_interpolated(self):
        dispatch, _ = decide(None, True, sha='')
        self.assertTrue(dispatch)


class DispatchCommandContractTests(unittest.TestCase):
    def test_workflow_file_keeps_github_cron_as_primary_trigger(self):
        text = (Path(__file__).parents[1] / '.github/workflows/build.yml').read_text()
        self.assertIn('workflow_dispatch:', text)
        self.assertEqual(text.count('cron:'), 4)

    def test_timer_units_exist_and_do_not_overlap_github_cron(self):
        for name in ['omniroute-hourly-kick.service', 'omniroute-hourly-kick.timer']:
            self.assertTrue((Path(__file__).parents[1] / 'ops/systemd' / name).is_file(), name)
        timer = (Path(__file__).parents[1] / 'ops/systemd/omniroute-hourly-kick.timer').read_text()
        self.assertIn('Persistent=yes', timer)
        self.assertIn('14,44', timer)
        self.assertNotIn('07,22,37,52', timer)


if __name__ == '__main__':
    unittest.main()
