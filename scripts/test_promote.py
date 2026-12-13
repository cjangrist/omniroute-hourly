#!/usr/bin/env python3
"""Latest must track the newest build timestamp and never regress to an older image."""
import importlib.util
from pathlib import Path
import unittest
import urllib.error

spec = importlib.util.spec_from_file_location(
    'promote_latest', Path(__file__).with_name('promote-latest.py'))
promote_latest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(promote_latest)

build_timestamp = promote_latest.build_timestamp
decide = promote_latest.promotion_decision

NEW = '3.8.56-1797149687-6712946e4b58'
OLD = '3.8.56-1797102386-68b36bec98bf'
NEW_DIGEST = 'sha256:' + 'e5' * 32
OLD_DIGEST = 'sha256:' + 'cb' * 32


class BuildTimestamp(unittest.TestCase):
    def test_parses_embedded_timestamp(self):
        self.assertEqual(build_timestamp(NEW), 1797149687)

    def test_tolerates_versions_with_hyphens(self):
        self.assertEqual(build_timestamp('3.8.56-rc.1-1797149687-6712946e4b58'), 1797149687)

    def test_rejects_untimestamped_versions(self):
        for version in ('latest', '3.8.56', '3.8.56-6712946e4b58', '', None):
            self.assertIsNone(build_timestamp(version), version)

    def test_ignores_commit_sha_digits(self):
        self.assertIsNone(build_timestamp('3.8.56-1234567890123456'))


class PromotionDecision(unittest.TestCase):
    def test_promotes_when_latest_absent(self):
        self.assertEqual(decide(NEW, NEW_DIGEST, None, None)[0], 'promote')

    def test_promotes_newer_build(self):
        self.assertEqual(decide(NEW, NEW_DIGEST, OLD, OLD_DIGEST)[0], 'promote')

    def test_keeps_newer_latest_when_older_build_publishes(self):
        action, reason = decide(OLD, OLD_DIGEST, NEW, NEW_DIGEST)
        self.assertEqual(action, 'skip')
        self.assertIn('newer than this build', reason)

    def test_no_op_when_latest_is_this_build(self):
        self.assertEqual(decide(NEW, NEW_DIGEST, NEW, NEW_DIGEST)[0], 'current')

    def test_keeps_latest_on_timestamp_tie_with_other_digest(self):
        rival = f'3.8.56-1797149687-{"a" * 12}'
        self.assertEqual(decide(NEW, NEW_DIGEST, rival, OLD_DIGEST)[0], 'skip')

    def test_restores_latest_that_lost_its_timestamp(self):
        action, reason = decide(NEW, NEW_DIGEST, 'handrolled', OLD_DIGEST)
        self.assertEqual(action, 'promote')
        self.assertIn('no build timestamp', reason)

    def test_rejects_candidate_without_timestamp(self):
        with self.assertRaises(ValueError):
            decide('3.8.56', NEW_DIGEST, OLD, OLD_DIGEST)

    def test_ordering_holds_across_a_release_series(self):
        series = [f'3.8.56-{1797000000 + step:010d}-{"0" * 12}' for step in range(0, 500, 100)]
        digests = [f'sha256:{index:064x}' for index in range(len(series))]
        for newer in range(1, len(series)):
            for older in range(newer):
                self.assertEqual(
                    decide(series[newer], digests[newer], series[older], digests[older])[0],
                    'promote')
                self.assertEqual(
                    decide(series[older], digests[older], series[newer], digests[newer])[0],
                    'skip')


class ReadLatestFailsClosed(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, promote_latest, 'package_token', promote_latest.package_token)
        self.addCleanup(setattr, promote_latest, 'fetch', promote_latest.fetch)
        promote_latest.package_token = lambda package: 'token'

    def raise_http(self, code):
        def stub(url, token, accept):
            raise urllib.error.HTTPError(url, code, 'boom', {}, None)
        promote_latest.fetch = stub

    def test_missing_tag_reports_absence(self):
        self.raise_http(404)
        self.assertEqual(promote_latest.read_latest('ghcr.io/owner/pkg'), (None, None))

    def test_registry_outage_raises_instead_of_reporting_absence(self):
        for code in (401, 403, 429, 500, 503):
            self.raise_http(code)
            with self.assertRaises(urllib.error.HTTPError, msg=code):
                promote_latest.read_latest('ghcr.io/owner/pkg')

    def test_rejects_registry_without_a_valid_digest(self):
        promote_latest.fetch = lambda url, token, accept: ({'config': {'digest': 'x'}}, 'not-a-digest')
        with self.assertRaises(ValueError):
            promote_latest.read_latest('ghcr.io/owner/pkg')

    def test_rejects_non_ghcr_images(self):
        with self.assertRaises(ValueError):
            promote_latest.read_latest('docker.io/owner/pkg')


class WorkflowWiring(unittest.TestCase):
    def setUp(self):
        self.text = (Path(__file__).parents[1] / '.github/workflows/build.yml').read_text()

    def test_promotion_is_delegated_to_the_guarded_script(self):
        self.assertIn('run: python3 scripts/promote-latest.py', self.text)

    def test_no_unguarded_latest_retag_remains(self):
        self.assertNotIn('-t "$IMAGE:latest"', self.text)


if __name__ == '__main__':
    unittest.main()
