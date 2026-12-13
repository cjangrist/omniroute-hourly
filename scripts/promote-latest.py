#!/usr/bin/env python3
"""Move GHCR latest forward in build time only, so latest is always the newest built image."""
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request

DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
STAMP = re.compile(r'-(\d{10,})-[0-9a-f]{12}$')
ACCEPT = ', '.join([
    'application/vnd.oci.image.manifest.v1+json',
    'application/vnd.oci.image.index.v1+json',
    'application/vnd.docker.distribution.manifest.v2+json',
    'application/vnd.docker.distribution.manifest.list.v2+json',
])


def build_timestamp(version):
    """Unix build time embedded in a version tag by resolve-upstream, or None when absent."""
    match = STAMP.search(version or '')
    return int(match.group(1)) if match else None


def package_token(package):
    query = urllib.parse.urlencode({'service': 'ghcr.io', 'scope': f'repository:{package}:pull'})
    with urllib.request.urlopen('https://ghcr.io/token?' + query, timeout=15) as response:
        return json.load(response)['token']


def fetch(url, token, accept):
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + token,
                                                   'Accept': accept})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response), response.headers.get('Docker-Content-Digest', '')


def read_latest(image):
    """Return (digest, version label) for image:latest, or (None, None) when the tag is absent.

    A registry outage raises instead of reporting absence, so an unreadable latest can never
    be mistaken for a missing one and silently overwritten.
    """
    if not image.startswith('ghcr.io/'):
        raise ValueError('Only GHCR is supported')
    package = image.removeprefix('ghcr.io/')
    token = package_token(package)
    try:
        manifest, digest = fetch(f'https://ghcr.io/v2/{package}/manifests/latest', token, ACCEPT)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            error.close()
            return None, None
        raise
    if not DIGEST.fullmatch(digest):
        raise ValueError('GHCR did not return a valid latest digest')
    config = manifest.get('config')
    if not config:
        return digest, None
    blob, _ = fetch(f'https://ghcr.io/v2/{package}/blobs/{config["digest"]}', token, '*/*')
    labels = (blob.get('config') or {}).get('Labels') or {}
    return digest, labels.get('org.opencontainers.image.version')


def promotion_decision(candidate_version, candidate_digest, current_version, current_digest):
    """Decide whether candidate becomes latest, keyed on the embedded build timestamp."""
    candidate = build_timestamp(candidate_version)
    if candidate is None:
        raise ValueError(f'Candidate version carries no build timestamp: {candidate_version}')
    if current_digest is None:
        return 'promote', 'latest does not exist yet'
    if current_digest == candidate_digest:
        return 'current', f'latest already points at this build ({candidate_version})'
    current = build_timestamp(current_version)
    if current is None:
        return 'promote', f'latest carries no build timestamp ({current_version!r}); restoring it'
    if candidate > current:
        return 'promote', f'this build ({candidate}) is newer than latest ({current})'
    if candidate == current:
        return 'skip', f'latest shares this build timestamp ({current}) on a different digest'
    return 'skip', f'latest ({current}) is newer than this build ({candidate})'


def promote(image, digest):
    subprocess.run(['docker', 'buildx', 'imagetools', 'create', '--prefer-index=false',
                    '-t', f'{image}:latest', f'{image}@{digest}'], check=True)


def summarise(line):
    print(line)
    path = os.environ.get('GITHUB_STEP_SUMMARY')
    if path:
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(line + '\n')


def main():
    image = os.environ['IMAGE']
    version = os.environ['VERSION']
    digest = os.environ['IMAGE_DIGEST']
    current_digest, current_version = read_latest(image)
    action, reason = promotion_decision(version, digest, current_version, current_digest)
    if action == 'skip':
        summarise(f'::warning::Kept latest on {current_version}: {reason}')
        return
    if action == 'promote':
        promote(image, digest)
        confirmed_digest, confirmed_version = read_latest(image)
        if confirmed_digest != digest:
            raise SystemExit(f'latest resolves to {confirmed_digest}, expected {digest}')
        if build_timestamp(confirmed_version) != build_timestamp(version):
            raise SystemExit(f'latest reports version {confirmed_version}, expected {version}')
    summarise(f'latest -> {version} ({digest}): {reason}')


if __name__ == '__main__':
    main()
