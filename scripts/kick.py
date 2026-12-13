#!/usr/bin/env python3
"""Safety-net dispatcher: kick the hourly workflow only when GitHub cron goes quiet.

GitHub `schedule` events are best-effort and this repo relies on them for hourly
checks. This host timer is the backup: it dispatches when a recent run failed, when
no run has started within the quiet window and the release/digest gate in
`check-upstream.py` says a build is required, or when that gate itself errors
(fail open). A healthy recent run keeps it silent, so GitHub cron stays primary and
a false kick only produces an in-workflow skip, never a forced rebuild.
"""
import importlib.util
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = "cjangrist/omniroute-hourly"
IMAGE = f"ghcr.io/{REPO}"
UPSTREAM = "diegosouzapw/OmniRoute"
WORKFLOW = "build.yml"
DEFAULT_QUIET_HOURS = "2.5"


def api(path, jq=None):
    command = ["gh", "api", path]
    if jq:
        command += ["--jq", jq]
    return subprocess.check_output(command, text=True)


def parse_timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def latest_run():
    runs = json.loads(api(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?per_page=1"))["workflow_runs"]
    return runs[0] if runs else None


def run_is_recent(run, now, quiet_hours):
    return bool(run) and now - parse_timestamp(run["created_at"]) <= timedelta(hours=quiet_hours)


def dispatch_decision(run, now, quiet_hours, build_required, upstream_sha, gate_error):
    """Return (dispatch, reason); build_required=None means the gate failed (fail open)."""
    if run_is_recent(run, now, quiet_hours):
        if run["status"] != "completed":
            return False, "a run is already in progress"
        if run["conclusion"] == "success":
            return False, "a recent run succeeded; GitHub cron is healthy"
        return True, f"recent run ended '{run['conclusion']}'; retrying"
    if build_required is None:
        return True, f"gate error ({gate_error}); fail-open backup dispatch"
    if build_required:
        return True, f"upstream {upstream_sha[:12]} is not the published image"
    return False, "published snapshot already matches upstream; nothing to kick"


def build_gate(upstream_sha):
    """Reuse check-upstream.py's exact gate. Returns (build_required, error, digest);
    build_required=None means the gate errored and the caller must fail open."""
    spec = importlib.util.spec_from_file_location("check_upstream", Path(__file__).with_name("check-upstream.py"))
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load check-upstream.py gate")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)

    def read_metadata(asset):
        with urllib.request.urlopen(asset["browser_download_url"], timeout=30) as response:
            return json.load(response)

    def read_latest():
        return gate.latest_digest(IMAGE)

    digest = {"value": None}

    def read_run(run_id):
        return json.loads(api(f"repos/{REPO}/actions/runs/{run_id}"))

    pages = json.loads(subprocess.check_output(
        ["gh", "api", "--paginate", "--slurp", f"repos/{REPO}/releases?per_page=100"], text=True))
    releases = [release for page in pages for release in page]

    def read_latest_and_remember():
        digest["value"] = read_latest()
        return digest["value"]

    try:
        required = gate.should_build(upstream_sha, releases, read_metadata, read_run, read_latest_and_remember)
    except Exception as error:  # noqa: BLE001 - fail open is the design
        return None, error, digest["value"]
    return required, None, digest["value"]


def main():
    quiet_hours = float(os.environ.get("OMNIROUTE_QUIET_HOURS", DEFAULT_QUIET_HOURS))
    try:
        upstream_sha = api(f"repos/{UPSTREAM}/commits/HEAD", jq=".sha").strip()
    except subprocess.CalledProcessError as error:
        sys.exit(f"backup dispatch aborted: cannot resolve upstream commit: {error}")
    if len(upstream_sha) != 40:
        sys.exit(f"backup dispatch aborted: invalid upstream commit {upstream_sha!r}")

    now = datetime.now(timezone.utc)
    run = latest_run()
    required, gate_error, digest = build_gate(upstream_sha)
    dispatch, reason = dispatch_decision(run, now, quiet_hours, required, upstream_sha, gate_error)

    if not dispatch:
        print(f"backup dispatch skipped: {reason}")
        return
    subprocess.run(["gh", "workflow", "run", WORKFLOW, "--repo", REPO, "--ref", "main"], check=True)
    print(f"backup dispatched {WORKFLOW}: {reason} (image digest {digest or 'unknown'})")


if __name__ == "__main__":
    main()
