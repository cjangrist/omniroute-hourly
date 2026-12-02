"""Commit gating: no change succeeds, failures retry, and API errors stay visible."""
from email.message import Message
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.error import HTTPError

spec = importlib.util.spec_from_file_location('check', Path(__file__).with_name('check-upstream.py'))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class CommitGateTests(unittest.TestCase):
    def setUp(self):
        self.release = {'draft': False, 'prerelease': False, 'immutable': True,
                        'published_at': '2026-10-18T18:00:00Z',
                        'assets': [{'name': 'build-metadata.json'}]}
        self.digest = 'sha256:' + '1' * 64
        self.latest = Mock(return_value=self.digest)
        self.metadata = Mock(return_value={'upstream_commit': 'a' * 40,
                                          'digest': self.digest,
                                          'workflow_run': 'https://example.com/runs/123'})
        self.run = Mock(return_value={'status': 'completed', 'conclusion': 'success'})

    def test_unchanged_success_skips(self):
        self.assertFalse(check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest))

    def test_missing_or_stale_latest_is_not_a_skip(self):
        for current in [None, 'sha256:' + '2' * 64]:
            with self.subTest(current=current):
                self.latest.return_value = current
                self.assertTrue(check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest))

    def test_registry_failure_is_not_a_skip(self):
        self.latest.side_effect = RuntimeError('GHCR unavailable')
        with self.assertRaisesRegex(RuntimeError, 'GHCR unavailable'):
            check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest)

    def test_malformed_release_digest_is_not_a_skip(self):
        self.metadata.return_value['digest'] = 'invalid'
        with self.assertRaisesRegex(ValueError, 'valid image digest'):
            check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest)
        self.latest.assert_not_called()

    def test_new_commit_builds(self):
        self.assertTrue(check.should_build('b' * 40, [self.release], self.metadata, self.run, self.latest))
        self.run.assert_not_called()
        self.latest.assert_not_called()

    def test_failed_or_incomplete_publication_retries(self):
        for status, conclusion in [('completed', 'failure'), ('in_progress', None), ('completed', 'cancelled')]:
            self.run.return_value = {'status': status, 'conclusion': conclusion}
            self.assertTrue(check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest))

    def test_drafts_prereleases_and_unlocked_releases_do_not_suppress(self):
        for key, value in [('draft', True), ('prerelease', True), ('immutable', False)]:
            release = dict(self.release, **{key: value})
            self.assertTrue(check.should_build('a' * 40, [release], self.metadata, self.run, self.latest))
        self.metadata.assert_not_called()

    def test_empty_repository_builds(self):
        self.assertTrue(check.should_build('a' * 40, [], self.metadata, self.run, self.latest))

    def test_release_order_does_not_depend_on_version_or_hash(self):
        older = dict(self.release, published_at='2026-10-17T18:00:00Z', assets=[])
        self.assertFalse(check.should_build('a' * 40, [older, self.release], self.metadata, self.run, self.latest))

    def test_api_failures_are_not_no_change_success(self):
        self.metadata.side_effect = RuntimeError('API unavailable')
        with self.assertRaises(RuntimeError):
            check.should_build('a' * 40, [self.release], self.metadata, self.run, self.latest)

    def test_registry_head_requests_live_latest(self):
        response = MagicMock()
        response.__enter__.return_value.headers = {'Docker-Content-Digest': self.digest}
        with patch.object(check.urllib.request, 'urlopen', side_effect=[io.BytesIO(b'{"token":"mock"}'), response]) as urlopen:
            self.assertEqual(check.latest_digest('ghcr.io/owner/image'), self.digest)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), 'HEAD')
        self.assertEqual(request.full_url, 'https://ghcr.io/v2/owner/image/manifests/latest')
        response.__enter__.return_value.headers.clear()
        with patch.object(check.urllib.request, 'urlopen', side_effect=[io.BytesIO(b'{"token":"mock"}'), response]):
            with self.assertRaisesRegex(ValueError, 'valid latest digest'):
                check.latest_digest('ghcr.io/owner/image')

    def test_registry_distinguishes_missing_tag_from_http_errors(self):
        for status in [404, 401, 429, 503]:
            with self.subTest(status=status):
                url = 'https://ghcr.io/v2/owner/image/manifests/latest'
                with HTTPError(url, status, 'test', Message(), io.BytesIO()) as err, \
                        patch.object(check.urllib.request, 'urlopen', side_effect=[io.BytesIO(b'{"token":"mock"}'), err]):
                    if status == 404:
                        self.assertIsNone(check.latest_digest('ghcr.io/owner/image'))
                    else:
                        with self.assertRaises(HTTPError):
                            check.latest_digest('ghcr.io/owner/image')

    def test_build_is_gated_before_upstream_execution(self):
        text = (Path(__file__).parents[1] / '.github/workflows/build.yml').read_text()
        self.assertIn("if: needs.check.outputs.build == 'true'", text)
        self.assertEqual(text.count('python3 scripts/resolve-upstream.py'), 1)
        self.assertIn('ref: ${{ needs.check.outputs.sha }}', text)


if __name__ == '__main__':
    unittest.main()
