#!/usr/bin/env python3
"""Record .deb identities from a prepared oracle container, never package source."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import urlsplit

BASE = 'docker.io/library/ubuntu:24.04@sha256:a2d43bffc46670d7108bb3c0468c67c5557c4c92e83e1e34cbff1322ad1b94dc'
SNAPSHOT = 'https://snapshot.ubuntu.com/ubuntu/'


def snapshot_url(uri, stamp):
    parts = urlsplit(uri)
    archive, marker, path = parts.path.partition('/pool/')
    if (parts.scheme not in ('http', 'https') or parts.netloc not in
            ('archive.ubuntu.com', 'security.ubuntu.com', 'snapshot.ubuntu.com')
            or not marker or not path or not archive.startswith('/ubuntu') or parts.query or parts.fragment):
        raise ValueError(f'not an Ubuntu pool URL: {uri}')
    return f'{SNAPSHOT}{stamp}/pool/{path}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', required=True, help='date of the prepared package set (YYYYMMDDTHHMMSSZ)')
    stamp = parser.parse_args().snapshot
    try:
        if not re.fullmatch(r'\d{8}T\d{6}Z', stamp):
            raise ValueError
        datetime.strptime(stamp, '%Y%m%dT%H%M%SZ')
    except ValueError:
        parser.error('--snapshot must be a valid UTC timestamp (YYYYMMDDTHHMMSSZ)')
    rows = []
    for p in sorted(Path('/var/cache/apt/archives').glob('*.deb')):
        package, version = subprocess.check_output(['dpkg-deb', '-f', str(p), 'Package', 'Version'], text=True).splitlines()
        package = package.removeprefix('Package: ')
        version = version.removeprefix('Version: ')
        output = subprocess.check_output(['apt-get', '--print-uris', 'download', f'{package}={version}'], text=True)
        uri = next(shlex.split(line)[0] for line in output.splitlines() if line.startswith("'"))
        with p.open('rb') as file:
            sha = hashlib.file_digest(file, 'sha256').hexdigest()
        rows.append({'name': package, 'version': version, 'filename': p.name,
                     'url': snapshot_url(uri, stamp), 'sha256': sha})
    print(json.dumps({'base': BASE, 'packages': rows}, indent=2))


if __name__ == '__main__':
    main()
