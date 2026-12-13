#!/usr/bin/env python3
"""Exercise the oracle package entry point without WAN traffic or an image engine."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BODY = b'locked oracle package bytes\n' * 64
BINUTILS = 'binutils-x86-64-linux-gnu'
LIVE = 'https://archive.ubuntu.com/ubuntu/'
SNAPSHOT = 'https://snapshot.ubuntu.com/ubuntu/'

# Keep the same pool path as the real package, but use small, known bytes. The
# stub behaves like one curl attempt: 22 on HTTP errors, 0 plus bytes on success.
CURL = '''
import json, os, pathlib, sys
args = sys.argv[1:]
url = next(a for a in args if a.startswith('https://'))
source = 'snapshot' if '://snapshot.ubuntu.com/' in url else 'live'
record = pathlib.Path(os.environ['TEST_RECORD'])
previous = [json.loads(l)[0] for l in record.read_text().splitlines()] if record.exists() else []
with record.open('a') as log:
    log.write(json.dumps([source, args]) + '\\n')
plan = json.loads(os.environ['TEST_PLAN'])[source]
answer = plan[min(previous.count(source), len(plan) - 1)]
if '--write-out' in args:
    print('200' if answer == 'corrupt' else answer, end='')
if answer in (200, 'corrupt'):
    pathlib.Path(args[args.index('-o') + 1]).write_bytes(
        pathlib.Path(os.environ['TEST_BODY']).read_bytes() if answer == 200 else b'wrong bytes')
    sys.exit(0)
sys.exit(22)
'''


class Fixture:
    def __init__(self, directory):
        self.root = Path(directory)
        script = Path('tools/in-container')
        (self.root / 'tools').mkdir()
        shutil.copyfile(ROOT / script, self.root / script)
        lock = json.loads((ROOT / 'ci/oracle-lock.json').read_text())
        self.row = next(p for p in lock['packages'] if p['name'] == BINUTILS)
        self.row['sha256'] = hashlib.sha256(BODY).hexdigest()
        lock['packages'] = [self.row]
        (self.root / 'ci').mkdir()
        (self.root / 'ci/oracle-lock.json').write_text(json.dumps(lock))
        self.stage = self.root / 'target/container'
        self.package = self.stage / self.row['filename']
        self.record = self.root / 'requests.jsonl'
        body = self.root / 'expected'
        body.write_bytes(BODY)
        curl = self.root / 'curl'
        curl.write_text(f'#!{sys.executable}\n{CURL}')
        curl.chmod(0o755)
        self.env = dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}',
                        CLEF_CPUS='0', CLEF_ENGINE=str(self.root / 'no-engine-here'),
                        TEST_RECORD=str(self.record), TEST_BODY=str(body))

    def run(self, snapshot, live, *args):
        return subprocess.run([sys.executable, str(self.root / 'tools/in-container'), *args],
                              env=dict(self.env, TEST_PLAN=json.dumps({'snapshot': snapshot, 'live': live})),
                              capture_output=True, text=True, timeout=20)

    def attempts(self):
        if not self.record.exists():
            return []
        return [json.loads(line)[0] for line in self.record.read_text().splitlines()]


def retired_live_url(work):
    f = Fixture(work)
    p = f.run([503, 200], [404], '--fetch-only', '--require-empty')
    assert p.returncode == 0, f'exit={p.returncode} attempts={f.attempts()}; snapshot serves the locked bytes'
    assert f.attempts() == ['snapshot', 'live', 'snapshot'], f.attempts()
    assert f.package.read_bytes() == BODY
    assert sorted(x.name for x in f.stage.iterdir()) == [f.package.name]


ROWS = {'retired-live-url': retired_live_url}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--row', choices=ROWS)
    args = parser.parse_args()
    selected = {args.row: ROWS[args.row]} if args.row else ROWS
    failures = 0
    for name, row in selected.items():
        with tempfile.TemporaryDirectory(prefix='clef-oracle-fetch-') as work:
            try:
                row(work)
            except Exception as exc:
                print(f'FAIL {name}: {exc}', flush=True)
                failures += 1
            else:
                print(f'PASS {name}', flush=True)
    print(f'ORACLE-FETCH-ROWS rows={len(selected)} failed={failures}', flush=True)
    return int(failures != 0)


if __name__ == '__main__':
    sys.exit(main())
