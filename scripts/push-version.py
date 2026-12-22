#!/usr/bin/env python3
"""Push a new GHCR version, retrying only the observed unknown-blob error."""
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request


def require_new_tag(image, version):
    if not image.startswith('ghcr.io/'):
        raise SystemExit('Only GHCR is supported')
    name = image.removeprefix('ghcr.io/')
    query = urllib.parse.urlencode({'service': 'ghcr.io', 'scope': f'repository:{name}:pull'})
    with urllib.request.urlopen('https://ghcr.io/token?' + query, timeout=30) as response:
        token = json.load(response)['token']
    request = urllib.request.Request(
        f'https://ghcr.io/v2/{name}/manifests/{version}',
        headers={'Authorization': 'Bearer ' + token,
                 'Accept': ', '.join([
                     'application/vnd.oci.image.manifest.v1+json',
                     'application/vnd.oci.image.index.v1+json',
                     'application/vnd.docker.distribution.manifest.v2+json',
                     'application/vnd.docker.distribution.manifest.list.v2+json',
                 ])}, method='HEAD')
    try:
        with urllib.request.urlopen(request, timeout=30):
            raise SystemExit('Version tag already exists; refusing overwrite')
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        error.close()
    print('Version tag does not exist')


def docker_push(ref):
    unknown_blob = False
    with subprocess.Popen(['docker', 'push', ref], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, encoding='utf-8', errors='replace') as push:
        for line in push.stdout:
            print(line, end='', flush=True)
            if line.strip() == 'unknown blob':
                unknown_blob = True
        return push.wait(), unknown_blob


def push_version(image, version):
    delays = (10, 30)
    for attempt in range(len(delays) + 1):
        # A failed push may have committed the tag. Never push again unless it is absent.
        require_new_tag(image, version)
        status, unknown_blob = docker_push(f'{image}:{version}')
        if status == 0:
            return
        if not unknown_blob or attempt == len(delays):
            raise SystemExit(status)
        delay = delays[attempt]
        print(f'GHCR returned unknown blob; retrying in {delay}s', flush=True)
        time.sleep(delay)


if __name__ == '__main__':
    push_version(os.environ['IMAGE'], os.environ['VERSION'])
