#!/usr/bin/env python3
"""Skip only when GHCR latest is the successfully published upstream snapshot."""
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request


def api(path):
    return json.loads(subprocess.check_output(['gh', 'api', path], text=True))


DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def latest_digest(image):
    if not image.startswith('ghcr.io/'):
        raise ValueError('Only GHCR is supported')
    package = image.removeprefix('ghcr.io/')
    query = urllib.parse.urlencode({'service': 'ghcr.io', 'scope': f'repository:{package}:pull'})
    with urllib.request.urlopen('https://ghcr.io/token?' + query, timeout=15) as response:
        token = json.load(response)['token']
    request = urllib.request.Request(
        f'https://ghcr.io/v2/{package}/manifests/latest', method='HEAD',
        headers={'Authorization': 'Bearer ' + token,
                 'Accept': ', '.join([
                     'application/vnd.oci.image.manifest.v1+json',
                     'application/vnd.oci.image.index.v1+json',
                     'application/vnd.docker.distribution.manifest.v2+json',
                     'application/vnd.docker.distribution.manifest.list.v2+json',
                 ])})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            digest = response.headers.get('Docker-Content-Digest', '')
    except urllib.error.HTTPError as error:
        if error.code == 404:
            error.close()
            return None
        raise
    if not DIGEST.fullmatch(digest):
        raise ValueError('GHCR did not return a valid latest digest')
    return digest


def should_build(sha, releases, read_metadata, read_run, read_latest_digest):
    published = [r for r in releases if not r['draft'] and not r['prerelease']
                 and r.get('immutable')]
    if not published:
        return True
    latest = max(published, key=lambda r: r['published_at'])
    asset = next(a for a in latest['assets'] if a['name'] == 'build-metadata.json')
    metadata = read_metadata(asset)
    if metadata['upstream_commit'] != sha:
        return True
    # A release can exist before latest promotion fails. Never treat that as success.
    run_id = metadata['workflow_run'].rsplit('/', 1)[1]
    run = read_run(run_id)
    if run['status'] != 'completed' or run['conclusion'] != 'success':
        return True
    # Even a successful historic run cannot prove what the mutable tag serves now.
    digest = metadata['digest']
    if not DIGEST.fullmatch(digest):
        raise ValueError('Release metadata does not contain a valid image digest')
    return read_latest_digest() != digest


def main():
    repo = os.environ['GITHUB_REPOSITORY']
    # Resolver writes this exact snapshot; do not resolve the moving branch twice.
    values = dict(line.split('=', 1) for line in Path(os.environ['RESOLVED_OUTPUT']).read_text().splitlines())
    pages = json.loads(subprocess.check_output(
        ['gh', 'api', '--paginate', '--slurp', f'repos/{repo}/releases?per_page=100'], text=True))
    releases = [release for page in pages for release in page]
    def metadata(asset):
        with urllib.request.urlopen(asset['browser_download_url'], timeout=30) as response:
            return json.load(response)
    build = should_build(values['sha'], releases, metadata,
                         lambda run: api(f'repos/{repo}/actions/runs/{run}'),
                         lambda: latest_digest(values['image']))
    with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
        output.write(f'build={str(build).lower()}\n')
    message = ('Upstream commit is not the verified GHCR latest image; build required.' if build else
               'Upstream commit already matches the verified GHCR latest image; skipped successfully.')
    if cron := os.environ.get('SCHEDULE_CRON'):
        print(f'GitHub cron: {cron}')
    print(message)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            summary.write(f'## Upstream commit check\n{message}\n\nCommit: `{values["sha"]}`\n')


if __name__ == '__main__':
    main()
