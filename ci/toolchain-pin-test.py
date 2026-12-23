#!/usr/bin/env python3
"""Require every live toolchain path and source-policy digest to match the manifest."""
import argparse
from pathlib import Path
import re
import tomllib

TAG = 'x86_64-unknown-linux-gnu'


def check(root):
    pins = tomllib.loads((root/'wolf-toolchain.toml').read_text())
    staging = {name: f'.wolf-bin/{name}/{name}-{pins[name]["version"]}-{TAG}/{name}'
               for name in ('wolf', 'lupin')}
    rows = [('tools/gate', 'wolf', f"W=ROOT/'{staging['wolf']}'"),
            ('tools/gate', 'lupin', f"L=ROOT/'{staging['lupin']}'"),
            ('tools/native-logic-test', 'wolf', f"wolf = root / '{staging['wolf']}'"),
            ('tests/object-cli/run', 'wolf', 'W=${WOLF:-'+staging['wolf']+'}'),
            ('tests/object-cli/run', 'lupin', 'L=${LUPIN:-'+staging['lupin']+'}')]
    version = re.compile(r'^\d+\.\d+\.\d+$')
    sha = re.compile(r'^[0-9a-f]{64}$')
    failures = 0
    for name, pin in pins.items():
        if not version.fullmatch(pin['version']) or not sha.fullmatch(pin['sha256']):
            print(f'FAIL toolchain-pin wolf-toolchain.toml:{name}: expected release version and SHA256')
            failures += 1
    for path, name, expected in rows:
        if (root/path).read_text().splitlines().count(expected) != 1:
            print(f'FAIL toolchain-pin {path}:{name}: expected {staging[name]}')
            failures += 1
    sources = (root/'docs/SOURCES.md').read_text().splitlines()
    for name in staging:
        matching = [line for line in sources if line.startswith(f'| {name} |')]
        if (len(matching)!=1 or not matching[0].startswith(f'| {name} | {pins[name]["version"]},')
            or f'`{pins[name]["sha256"]}`' not in matching[0]):
            print(f'FAIL toolchain-pin docs/SOURCES.md:{name}: expected release and archive digest from wolf-toolchain.toml')
            failures += 1
    if not failures: print('PASS toolchain-pin all five staged paths and two source-policy entries match the manifest')
    return int(bool(failures))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    raise SystemExit(check(parser.parse_args().root))
