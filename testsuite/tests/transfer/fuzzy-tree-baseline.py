#!/usr/bin/env python3

import json
import os
import subprocess

from harness import TestContext, requires, run
from harness.environment import RSYNC, TOOLDIR
from harness.results import test_fail
from harness.rsync import forced_protocol, run_rsync

BLOCK = 1024


def put(path, data, stamp, mode, nsec=123456789):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    ns = stamp * 1_000_000_000 + nsec
    os.utime(path, ns=(ns, ns))
    return path


def test_stats(log, size, matched):
    lines = log.splitlines()
    if (f'Matched data: {matched} bytes' not in lines
            or f'Literal data: {size - matched} bytes' not in lines):
        test_fail(f'expected matched {matched}, literal {size - matched}:\n{log}')


@requires(transports={'pipe'}, protocols={29, 30, 31, 32, 33},
          mutates={'filesystem', 'process'}, tags={'transfer'})
def test(context: TestContext):
    capabilities = json.loads(run_rsync('-VV', capture_output=True).stdout)['capabilities']
    if not capabilities['fuzzy_tree']:
        return
    protocol = forced_protocol()
    if protocol is not None and protocol < 29:
        return

    block = BLOCK
    original = b''.join(bytes([i]) * block for i in range(64))
    updated = original[:-block] + b'\xff' * block
    unchanged = len(updated) - block
    stamp = 1_700_000_000
    entry = 'new/report'
    old_entry = 'old/report'

    # The optional index path must tolerate a tiny allocation limit.
    index_helper = TOOLDIR / 't_fuzzy_index'
    if not index_helper.is_file():
        test_fail('Missing fuzzy-tree test helper. Build it with: make t_fuzzy_index')
    index_root = context.scratch / 'index-allocation'
    put(index_root / 'old/report.bin', b'x' * 4096, stamp, 0o600)
    (index_root / 'new').mkdir()
    subprocess.run([str(index_helper), str(index_root)], check=True, timeout=10)

    src = context.scratch / 'baseline-source'
    put(src / entry, updated, stamp, 0o640)

    def run(dest, *options):
        result = run_rsync('-a', '--no-whole-file', '--stats', '--no-human-readable',
                           f'--block-size={block}', '--fuzzy-tree',
                           '--no-fuzzy-tree-extended', *options,
                           f'{src}/', f'{dest}/', capture_output=True)
        if result.returncode:
            test_fail(f'{dest.name}: rsync exited {result.returncode}: {result.stderr}')
        return result.stdout + result.stderr

    # Baseline mode keeps its read-only timing: --delete-before removes the
    # destination tree before lookup while --delete-after keeps the basis.
    for label, option, matched in (('delete-before', '--delete-before', 0),
                                   ('delete-after', '--delete-after', unchanged)):
        dest = context.scratch / f'baseline-{label}'
        put(dest / old_entry, original, stamp - 60, 0o600)
        log = run(dest, option)
        test_stats(log, len(updated), matched)
        if (dest / entry).read_bytes() != updated:
            test_fail(f'baseline {label}: wrong output')

    # Baseline mode refuses receiver filters even with a harmless filter.
    dest = context.scratch / 'baseline-filter'
    put(dest / old_entry, original, stamp - 60, 0o600)
    result = run_rsync('-a', '--no-whole-file', '--fuzzy-tree',
                       '--no-fuzzy-tree-extended', '--exclude=/unused/',
                       f'{src}/', f'{dest}/', capture_output=True, check=False)
    if (not result.returncode
            or '--fuzzy-tree cannot be combined with filters, --files-from or directory markers'
            not in result.stderr):
        test_fail(f'baseline filter was not refused: {result.stderr}')

    # Baseline mode does not use the extended same-parent fallback.
    same_parent = context.scratch / 'baseline-same-parent'
    put(same_parent / 'new/report.previous', original, stamp - 60, 0o600)
    log = run(same_parent)
    test_stats(log, len(updated), 0)

    # Baseline mode never clones a basis into the temporary output.
    if (protocol is None or protocol >= 31):
        dest = context.scratch / 'baseline-no-clone'
        basis = put(dest / old_entry, original, stamp - 60, 0o600)
        result = run_rsync('-a', '--no-whole-file', '--fuzzy-tree',
                           '--no-fuzzy-tree-extended', '--debug=FUZZY2',
                           '--stats', '--no-human-readable',
                           f'--block-size={block}', f'{src}/', f'{dest}/',
                           capture_output=True)
        if result.returncode:
            test_fail(f'baseline no-clone failed: {result.stderr}')
        if 'cloned fuzzy-tree basis' in result.stdout + result.stderr:
            test_fail('baseline mode cloned a fuzzy-tree basis')
        if basis.stat().st_size != len(original):
            test_fail('baseline mode changed the donor')


if __name__ == '__main__':
    run(test)
