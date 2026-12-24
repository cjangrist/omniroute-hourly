"""Hermetic regression tests for snapshot naming and release publication."""
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


resolver = load("resolver", "resolve-upstream.py")
release = load("release", "release.py")
SHA = "0123456789abcdef0123456789abcdef01234567"
TIMESTAMP = 1792155103
VERSION = f"3.8.52-{TIMESTAMP}-{SHA[:12]}"


class NamingTests(unittest.TestCase):
    def test_timestamp_precedes_hash(self):
        self.assertEqual(resolver.version_tag("3.8.52", SHA, TIMESTAMP), VERSION)

    def test_alphabetical_order_is_time_order_not_hash_order(self):
        tags = [resolver.version_tag("3.8.52", sha * 40, stamp)
                for sha, stamp in [("f", TIMESTAMP), ("0", TIMESTAMP + 1),
                                   ("a", TIMESTAMP + 2)]]
        self.assertEqual(sorted(reversed(tags)), tags)
        self.assertEqual(sorted(["v" + tag for tag in reversed(tags)]),
                         ["v" + tag for tag in tags])

    def test_same_source_rebuild_gets_a_new_tag(self):
        self.assertNotEqual(resolver.version_tag("3.8.52", SHA, TIMESTAMP),
                            resolver.version_tag("3.8.52", SHA, TIMESTAMP + 1))

    def test_fixed_width_and_boundaries(self):
        self.assertEqual(resolver.version_tag("1.0.0", SHA, 0),
                         f"1.0.0-0000000000-{SHA[:12]}")
        self.assertLess(resolver.version_tag("1.0.0", SHA, 999999999),
                        resolver.version_tag("1.0.0", SHA, 1000000000))
        self.assertIn("-9999999999-", resolver.version_tag("1.0.0", SHA, 9999999999))

    def test_invalid_inputs(self):
        cases = [("bad", SHA, TIMESTAMP), ("1.0.0", "bad", TIMESTAMP),
                 ("1.0.0+build", SHA, TIMESTAMP), ("1.0.0", SHA, -1),
                 ("1.0.0", SHA, 10**10), ("1.0.0", SHA, True),
                 ("1.0.0", SHA, "1792155103"), ("1.0.0", SHA, 1.5),
                 ("1.0.0-" + "a" * 110, SHA, TIMESTAMP)]
        for args in cases:
            with self.subTest(args=args), self.assertRaises(ValueError):
                resolver.version_tag(*args)

    def test_prerelease_version_is_preserved(self):
        self.assertEqual(resolver.version_tag("1.0.0-rc.1", SHA, TIMESTAMP),
                         f"1.0.0-rc.1-{TIMESTAMP}-{SHA[:12]}")

    def test_real_resolver_entrypoint_outputs_one_coherent_snapshot(self):
        replies = [{"default_branch": "release/v3.8.52"}, {"sha": SHA},
                   {"content": base64.b64encode(b'{"version":"3.8.52"}').decode()}]
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            output = Path(tmp) / "output"
            env = {"GITHUB_REPOSITORY": "Example/Builder", "GITHUB_OUTPUT": str(output)}
            with patch.dict(os.environ, env), patch.object(resolver, "api", side_effect=replies) as api, \
                    patch.object(resolver.time, "time", return_value=TIMESTAMP + 0.9) as clock, \
                    contextlib.redirect_stdout(io.StringIO()):
                resolver.main()
            values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        self.assertEqual(values["version"], VERSION)
        self.assertEqual(values["build_timestamp"], str(TIMESTAMP))
        self.assertEqual(values["sha"], SHA)
        self.assertEqual(values["image"], "ghcr.io/example/builder")
        clock.assert_called_once()
        self.assertTrue(api.call_args_list[1].args[0].endswith("release%2Fv3.8.52"))
        self.assertTrue(api.call_args_list[2].args[0].endswith("ref=" + SHA))


class PublicationTests(unittest.TestCase):
    def test_draft_assets_then_publish_and_require_lock(self):
        env = {"GITHUB_REPOSITORY": "example/builder", "VERSION": VERSION,
               "IMAGE": "ghcr.io/example/builder", "GITHUB_SHA": "b" * 40}
        metadata = {"version": VERSION, "automation_commit": "b" * 40,
                    "upstream_commit": SHA, "digest": "sha256:" + "a" * 64,
                    "workflow_run": "https://example.com/build"}
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            with contextlib.chdir(tmp), patch.dict(os.environ, env):
                Path("evidence").mkdir()
                Path("evidence/build-metadata.json").write_text(json.dumps(metadata))
                Path("evidence/vulnerabilities.json").write_text('{"Results": []}')
                assets = [{"name": "build-metadata.json"}, {"name": "vulnerabilities.json"}]
                replies = [[[]], "", [[{"id": 42, "tag_name": "v" + VERSION}]],
                           {"draft": True, "assets": assets}, "", {"draft": False, "prerelease": False, "immutable": True,
                                "assets": assets, "html_url": "https://example.com/release"}]
                with patch.object(release, "gh", side_effect=[json.dumps(r) for r in replies]) as gh, \
                        contextlib.redirect_stdout(io.StringIO()):
                    release.main()
                self.assertIn("--draft", gh.call_args_list[1].args)
                self.assertIn("draft=false", gh.call_args_list[4].args)
                self.assertIn("repos/example/builder/releases/42", gh.call_args_list[3].args)
                self.assertFalse(any("/releases/tags/" in str(c.args) for c in gh.call_args_list))
                self.assertFalse(any("--clobber" in c.args for c in gh.call_args_list))

    def run_publication(self, collection_replies):
        """Drive release.main with the given release-collection page replies in order.

        The gh and time.sleep mocks are kept on self.gh / self.sleep even when
        main() raises SystemExit, so callers can assert on how far publication got.
        """
        env = {"GITHUB_REPOSITORY": "example/builder", "VERSION": VERSION,
               "IMAGE": "ghcr.io/example/builder", "GITHUB_SHA": "b" * 40}
        metadata = {"version": VERSION, "automation_commit": "b" * 40,
                    "upstream_commit": SHA, "digest": "sha256:" + "a" * 64,
                    "workflow_run": "https://example.com/build"}
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            with contextlib.chdir(tmp), patch.dict(os.environ, env):
                Path("evidence").mkdir()
                Path("evidence/build-metadata.json").write_text(json.dumps(metadata))
                Path("evidence/vulnerabilities.json").write_text('{"Results": []}')
                asset_names = ["build-metadata.json", "vulnerabilities.json"]
                assets = [{"name": n} for n in asset_names]
                draft = {"id": 42, "tag_name": "v" + VERSION, "draft": True, "assets": assets}
                published = {"draft": False, "prerelease": False, "immutable": True,
                             "assets": assets, "html_url": "https://example.com/release"}
                # Every collection reply is a list of pages, as `gh --slurp` prints them.
                replies = ([[]], "", *collection_replies, draft, "", published)
                with patch.object(release, "gh", side_effect=[json.dumps(r) for r in replies]) as gh, \
                        patch.object(release.time, "sleep") as sleep:
                    self.gh, self.sleep = gh, sleep
                    with contextlib.redirect_stdout(io.StringIO()):
                        release.main()

    def test_draft_missing_on_first_read_is_polled_before_publishing(self):
        # GitHub's release collection can lag the create call (observed 2026-12-23);
        # a single early read must not abort an otherwise complete publication.
        self.run_publication([[[]], [[]], [[{"id": 42, "tag_name": "v" + VERSION}]]])
        gh, sleep = self.gh, self.sleep
        list_calls = [c for c in gh.call_args_list if "--paginate" in c.args]
        self.assertEqual(len(list_calls), 1 + 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertIn("repos/example/builder/releases/42", gh.call_args_list[-3].args)

    def test_draft_never_listed_fails_closed_without_publishing(self):
        empty_page = [[]]  # one --slurp reply: a single page with no releases
        with patch.object(release, "FIND_ATTEMPTS", 3), \
                self.assertRaisesRegex(SystemExit, "exactly one"):
            self.run_publication([empty_page] * 9)
        gh, sleep = self.gh, self.sleep
        # Bounded budget: three reads, two sleeps, and the draft was never published.
        self.assertEqual(len([c for c in gh.call_args_list if "--paginate" in c.args]), 1 + 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertFalse(any("PATCH" in str(c.args) for c in gh.call_args_list))

    def test_duplicate_drafts_fail_closed_immediately(self):
        duplicate_page = [[{"id": 42, "tag_name": "v" + VERSION},
                           {"id": 43, "tag_name": "v" + VERSION}]]  # one reply, one page
        with self.assertRaisesRegex(SystemExit, "exactly one"):
            self.run_publication([duplicate_page] * 9)
        gh, sleep = self.gh, self.sleep
        self.assertEqual(sleep.call_count, 0)
        self.assertFalse(any("PATCH" in str(c.args) for c in gh.call_args_list))

    def test_unlocked_publication_fails_closed(self):
        env = {"GITHUB_REPOSITORY": "example/builder", "VERSION": VERSION,
               "IMAGE": "ghcr.io/example/builder", "GITHUB_SHA": "b" * 40}
        metadata = {"version": VERSION, "automation_commit": "b" * 40,
                    "upstream_commit": SHA, "digest": "sha256:" + "a" * 64,
                    "workflow_run": "https://example.com/build"}
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            with contextlib.chdir(tmp), patch.dict(os.environ, env):
                Path("evidence").mkdir()
                Path("evidence/build-metadata.json").write_text(json.dumps(metadata))
                Path("evidence/vulnerabilities.json").write_text('{"Results": []}')
                assets = [{"name": "build-metadata.json"}, {"name": "vulnerabilities.json"}]
                replies = [[[]], "", [[{"id": 42, "tag_name": "v" + VERSION}]],
                           {"draft": True, "assets": assets}, "",
                           {"draft": False, "prerelease": False, "immutable": False}]
                with patch.object(release, "gh", side_effect=[json.dumps(r) for r in replies]) as gh, \
                        self.assertRaisesRegex(SystemExit, "not immutable"):
                    release.main()
                self.assertFalse(any("immutable-releases" in str(c.args) for c in gh.call_args_list))

    def test_existing_release_cannot_be_overwritten(self):
        env = {"GITHUB_REPOSITORY": "example/builder", "VERSION": VERSION, "GITHUB_SHA": "b" * 40}
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as tmp:
            with contextlib.chdir(tmp), patch.dict(os.environ, env):
                Path("evidence").mkdir()
                Path("evidence/build-metadata.json").write_text(json.dumps(
                    {"version": VERSION, "automation_commit": "b" * 40}))
                with patch.object(release, "gh", side_effect=[
                        json.dumps([[{"tag_name": "v" + VERSION}]])]) as gh, \
                        self.assertRaises(SystemExit):
                    release.main()
                self.assertEqual(gh.call_count, 1)


if __name__ == "__main__":
    unittest.main()
