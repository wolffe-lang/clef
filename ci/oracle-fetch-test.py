#!/usr/bin/env python3
"""Exercise the oracle package entry point without WAN traffic or an image engine."""
import argparse
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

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
if answer == 'short':
    pathlib.Path(args[args.index('-o') + 1]).write_bytes(b'partial transfer')
    sys.exit(28)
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
        self.engine = self.root / 'engine.jsonl'
        self.env = dict(os.environ, PATH=f'{self.root}:{os.environ["PATH"]}',
                        CLEF_CPUS='0', CLEF_ENGINE=str(self.root / 'no-engine-here'),
                        TEST_RECORD=str(self.record), TEST_BODY=str(body), TEST_ENGINE=str(self.engine))

    def stub_engine(self):
        path = Path(self.env['CLEF_ENGINE'])
        path.write_text(f'#!{sys.executable}\n' + '''
import json, os, sys
with open(os.environ['TEST_ENGINE'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
''')
        path.chmod(0o755)

    def seed(self, body):
        self.stage.mkdir()
        self.package.write_bytes(body)

    def denied(self, result, reason, *, package=True):
        name = self.package.name if package else str(self.stage)
        prefix = f'FETCH-FAILURE oracle-packages: {name}: {reason}'
        assert result.returncode == 2, (result.returncode, result.stdout, result.stderr)
        assert any(line.startswith(prefix) for line in result.stderr.splitlines()), result.stderr
        assert 'Traceback' not in result.stderr and not self.engine.exists()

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
    assert f.package.stat().st_mode & 0o044 == 0o044, 'APT must be able to read the staged deb'
    assert sorted(x.name for x in f.stage.iterdir()) == [f.package.name]
    assert 'ORACLE-PACKAGES files=1 cache=0 snapshot=1 live=0' in p.stdout


def snapshot_retry_ladder(work):
    f = Fixture(work)
    p = f.run([503, 502, 200], [503], '--fetch-only')
    assert p.returncode == 0, f'exit={p.returncode} attempts={f.attempts()}'
    assert f.attempts() == ['snapshot', 'live', 'snapshot', 'snapshot'], f.attempts()
    assert f.package.read_bytes() == BODY
    assert 'retry in 2s' in p.stderr and 'retry in 4s' in p.stderr, p.stderr


def snapshot_absent(work):
    f = Fixture(work)
    p = f.run([404], [200], '--fetch-only')
    assert p.returncode == 0 and f.package.read_bytes() == BODY, p.stderr
    assert f.attempts() == ['snapshot', 'live'], f.attempts()
    assert 'ORACLE-PACKAGES files=1 cache=0 snapshot=0 live=1' in p.stdout


def unavailable(work):
    f = Fixture(work)
    p = f.run([410], [404], '--fetch-only')
    f.denied(p, 'unavailable')
    assert f.attempts() == ['snapshot', 'live'], f.attempts()
    assert not list(f.stage.iterdir()), 'failed fetch left a file in the cache'


def transient_exhausted(work):
    f = Fixture(work)
    p = f.run(['short'], [503], '--fetch-only')
    f.denied(p, 'unavailable')
    assert f.attempts() == ['snapshot', 'live', 'snapshot', 'snapshot'], f.attempts()
    assert not list(f.stage.iterdir()), 'failed fetch left a file in the cache'


def corrupt_download(work):
    f = Fixture(work)
    p = f.run(['corrupt'], ['corrupt'], '--fetch-only')
    f.denied(p, 'digest mismatch')
    assert len(f.attempts()) == 1, 'mismatched bytes must not be retried'
    assert not list(f.stage.iterdir()), 'failed fetch left a file in the cache'


def corrupt_cache(work):
    f = Fixture(work)
    f.stage.parent.mkdir()
    f.seed(b'bad cache bytes')
    p = f.run([200], [200], '--offline')
    f.denied(p, 'digest mismatch from cache')
    assert not f.attempts() and f.package.read_bytes() == b'bad cache bytes'


def offline_missing(work):
    f = Fixture(work)
    p = f.run([200], [200], '--offline')
    f.denied(p, 'missing from offline cache')
    assert not f.attempts()


def offline_build(work):
    f = Fixture(work)
    f.stage.parent.mkdir()
    f.seed(BODY)
    f.stub_engine()
    p = f.run([503], [404], '--offline', 'tools/corpus', '--check')
    assert p.returncode == 0, p.stderr
    assert not f.attempts(), 'offline staging called curl'
    build, run = [json.loads(line) for line in f.engine.read_text().splitlines()]
    assert build[:3] == ['build', '--network', 'none'], build
    assert run[0] == 'run' and run[run.index('--network') + 1] == 'none', run
    assert run[-2:] == ['tools/corpus', '--check'], run
    recipe = (f.stage / 'Containerfile').read_text()
    assert 'sha256sum -c sums' in recipe
    assert '--no-download' not in recipe, 'APT needs local file acquisition even with the network disabled'
    assert 'apt-get install -y --no-install-recommends /packages/*.deb' in recipe
    assert 'ORACLE-PACKAGES files=1 cache=1 snapshot=0 live=0' in p.stdout


def cold_refuses_warm(work):
    f = Fixture(work)
    f.stage.parent.mkdir()
    f.seed(BODY)
    p = f.run([200], [200], '--fetch-only', '--require-empty')
    f.denied(p, 'cold fetch needs an empty directory', package=False)
    assert not f.attempts() and f.package.read_bytes() == BODY


def load_script(relpath):
    script = ROOT / relpath
    assert "if __name__ == '__main__':" in script.read_text(), f'no isolated policy in {relpath}'
    loader = SourceFileLoader(script.name, str(script))
    spec = spec_from_loader(loader.name, loader)
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


def workflow_job(name):
    text = (ROOT / '.github/workflows/ci.yml').read_text()
    return re.search(rf'^  {name}:\n(.*?)(?=^  [\w-]+:\n|\Z)', text.split('\njobs:\n', 1)[1], re.M | re.S)[1]


def fetch_budget(work):
    mod = load_script('tools/in-container')
    for name in ('linux', 'corpus'):
        minutes = int(re.search(r'^    timeout-minutes: (\d+)$', workflow_job(name), re.M)[1])
        assert 0 < mod.FETCH_SECONDS <= (minutes - 35) * 60, f'{name}: keep 35m outside the fetch budget'
    assert mod.RETRY_PAUSES == (2, 4)
    assert 0 < mod.CONNECT_SECONDS <= 10 and 0 < mod.ATTEMPT_SECONDS <= 90
    url = SNAPSHOT + '20261024T120000Z/pool/main/t/test/file.deb'
    out = Path(work) / 'partial'
    with patch.object(mod.time, 'monotonic', return_value=10), patch.object(mod.subprocess, 'run') as run:
        run.return_value = subprocess.CompletedProcess([], 22, stdout='503')
        mod.attempt(url, out, deadline=13)
        argv = run.call_args.args[0]
        assert argv[:2] == ['curl', '-q'] and '--retry' not in argv, argv
        for flag in ('--connect-timeout', '--max-time'):
            assert 0 < float(argv[argv.index(flag) + 1]) <= 3, argv
        for flag in ('--proto', '--proto-redir'):
            assert argv[argv.index(flag) + 1] == '=https', argv
        assert 0 < run.call_args.kwargs['timeout'] <= 3
        run.reset_mock()
        try:
            mod.attempt(url, out, deadline=10)
        except mod.BudgetExpired:
            pass
        else:
            raise AssertionError('fetch tried to proceed at exhausted set deadline')
        run.assert_not_called()
    with patch.object(mod.time, 'monotonic', return_value=13), patch.object(mod, 'attempt', return_value=(28, '000')) as get:
        try:
            mod.download({'filename': 'file.deb', 'url': url}, out, deadline=13)
        except mod.FetchFailure as exc:
            assert str(exc).startswith('file.deb: fetch budget exhausted')
        else:
            raise AssertionError('expired deadline not named')
        get.assert_called_once()
        assert not list(out.parent.iterdir()), 'timeout left a partial package'


def nightly_cold_wiring(_):
    linux = workflow_job('linux')
    assert re.search(r"uses: actions/cache@v4\n        if: \$\{\{ github.event_name != 'schedule' \}\}\n"
                     r"        with:\n          path: target/container\n", linux), 'nightly restores oracle packages'
    assert re.search(r"name: fetch oracle packages cold\n        if: \$\{\{ github.event_name == 'schedule' \}\}\n"
                     r"        run: tools/in-container --fetch-only --require-empty\n", linux), 'no nightly cold fetch'
    assert 'python3 -I ci/oracle-fetch-test.py' in workflow_job('plan-test'), 'no lightweight hosted oracle fetch gate'


def lock_links(_):
    raw = (ROOT / 'ci/oracle-lock.json').read_bytes()
    lock = json.loads(raw)
    int_lock = json.loads((ROOT / 'ci/integration-lock.json').read_text())
    sha = hashlib.sha256(raw).hexdigest()
    assert int_lock['oracle_lock_sha256'] == sha and int_lock['base'] == 'localhost/clef-oracle:' + sha[:16]
    rows = lock['packages']
    assert all(set(p) == {'name', 'version', 'filename', 'url', 'sha256'} for p in rows)
    stamps = [re.match(re.escape(SNAPSHOT) + r'(\d{8}T\d{6}Z)/pool/', p['url']) for p in rows]
    assert all(stamps) and len({m[1] for m in stamps}) == 1, 'lock must use one dated snapshot'
    sums = ''.join(f"{p['sha256']}  {p['filename']}\n" for p in rows)
    assert (ROOT / 'ci/packages.sha256').read_text() == sums, 'package sum list disagrees with the lock'


def lock_generator(_):
    mod = load_script('tools/lock-packages.py')
    stamp = '20261024T120000Z'
    pool = 'pool/main/a/archive/package_2%2b3_amd64.deb'
    expected = f'{SNAPSHOT}{stamp}/{pool}'
    assert mod.snapshot_url('http://archive.ubuntu.com/ubuntu/' + pool, stamp) == expected
    assert mod.snapshot_url('https://security.ubuntu.com/ubuntu/' + pool, stamp) == expected
    for args in ([], ['--snapshot', '20260231T120000Z']):
        p = subprocess.run([sys.executable, str(ROOT / 'tools/lock-packages.py'), *args],
                           capture_output=True, text=True, timeout=5)
        assert p.returncode == 2 and '--snapshot' in p.stderr, (p.returncode, p.stderr)


ROWS = {'retired-live-url': retired_live_url, 'snapshot-retry-ladder': snapshot_retry_ladder,
        'snapshot-absent': snapshot_absent, 'unavailable': unavailable,
        'transient-exhausted': transient_exhausted, 'corrupt-download': corrupt_download,
        'corrupt-cache': corrupt_cache, 'offline-missing': offline_missing,
        'offline-build': offline_build, 'cold-refuses-warm': cold_refuses_warm,
        'fetch-budget': fetch_budget, 'nightly-cold-wiring': nightly_cold_wiring, 'lock-links': lock_links,
        'lock-generator-stamp': lock_generator}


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
