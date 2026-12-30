#!/usr/bin/env python3

import json
import os

from harness import TestContext, requires, run
from harness.environment import RSYNC
from harness.results import test_fail
from harness.rsync import forced_protocol, rsh_cmd, rsync_path_arg, run_rsync

BLOCK = 1024


def put(path, data, stamp, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(mode)
    ns = stamp * 1_000_000_000 + 123_456_789
    os.utime(path, ns=(ns, ns))
    return path


def attributes(path):
    st = path.stat()
    return stat_mode(st), int(st.st_mtime)


def stat_mode(st):
    import stat
    return stat.S_IMODE(st.st_mode)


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

    def run(dest, source, *options):
        result = run_rsync('-a', '--no-whole-file', '--stats', '--no-human-readable',
                           f'--block-size={block}', *options,
                           f'{source}/', f'{dest}/', capture_output=True)
        if result.returncode:
            test_fail(f'{dest.name}: rsync exited {result.returncode}: {result.stderr}')
        return result.stdout + result.stderr

    def expect_stats(log, size, matched):
        lines = log.splitlines()
        if (f'Matched data: {matched} bytes' not in lines
                or f'Literal data: {size - matched} bytes' not in lines):
            test_fail(f'expected matched {matched}, literal {size - matched}:\n{log}')

    # Explicit --fuzzy-tree-extended alone implies --fuzzy-tree.
    src = context.scratch / 'extended-src'
    source = put(src / entry, updated, stamp, 0o640)
    dest = context.scratch / 'extended-copy'
    put(dest / old_entry, original, stamp - 60, 0o600)
    log = run(dest, src, '--fuzzy-tree-extended')
    expect_stats(log, len(updated), unchanged)
    output = dest / entry
    if output.read_bytes() != updated or attributes(output) != attributes(source):
        test_fail('explicit --fuzzy-tree-extended produced wrong output')

    # --fuzzy-tree-extended exact copy under --delete does not link: inode
    # sharing requires the explicit --fuzzy-tree-link gate.
    dest = context.scratch / 'extended-delete-copy'
    basis = put(dest / old_entry, updated, stamp, 0o600)
    old_inode = basis.stat().st_ino
    exact_options = ['--checksum'] if protocol is not None and protocol < 31 else []
    log = run(dest, src, '--fuzzy-tree-extended', '--delete', '--info=copy1',
              *exact_options)
    if 'Literal data: 0 bytes' not in log or 'Matched data: 0 bytes' not in log:
        test_fail(f'extended exact copy transferred data: {log}')
    if '(copy)' not in log or '(link)' in log:
        test_fail(f'extended delete copied the exact basis without the link gate: {log}')
    if (dest / entry).stat().st_ino == old_inode:
        test_fail('--fuzzy-tree-extended linked an exact basis without --fuzzy-tree-link')
    if (dest / old_entry).exists():
        test_fail('--fuzzy-tree-extended --delete retained the old copy')

    # --fuzzy-tree-link propagates to a remote receiver for both directions.
    for direction in ('push', 'pull'):
        remote_src = context.scratch / f'remote-src-{direction}'
        remote_dest = context.scratch / f'remote-dest-{direction}'
        put(remote_src / entry, updated, stamp, 0o640)
        basis = put(remote_dest / old_entry, updated, stamp, 0o640)
        old_inode = basis.stat().st_ino
        args = ['-a', '--no-whole-file', '--fuzzy-tree-link', '--delete',
                '--info=copy1', '--stats', '--no-human-readable',
                f'--rsh={rsh_cmd()}', f'--rsync-path={rsync_path_arg()}']
        if direction == 'push':
            args += [f'{remote_src}/', f'lh:{remote_dest}/']
        else:
            args += [f'lh:{remote_src}/', f'{remote_dest}/']
        result = run_rsync(*args, capture_output=True)
        if result.returncode:
            test_fail(f'remote {direction} link failed: {result.stderr}')
        log = result.stdout + result.stderr
        if 'found tree basis:' not in log or '(link)' not in log:
            test_fail(f'remote {direction} did not hard-link the tree basis: {log}')
        if (remote_dest / entry).stat().st_ino != old_inode:
            test_fail(f'remote {direction} did not preserve the donor inode')
        if (remote_dest / entry).read_bytes() != updated:
            test_fail(f'remote {direction} produced wrong output')

    # Receiver filters (plain, merge file, per-directory file) must be
    # honored by the extended tree scan.
    filtered_src = context.scratch / 'filtered-src'
    put(filtered_src / 'new/report', updated, stamp, 0o640)
    rules = context.scratch / 'merge.rules'
    rules.write_text('- /old/\n')
    for label, candidate, options, matched in (
        ('exclude-hit', 'old/report', ('--fuzzy-tree-extended', '--exclude=/old/'), 0),
        ('exclude-miss', 'old/report', ('--fuzzy-tree-extended', '--exclude=/unused/'), unchanged),
        ('merge-hit', 'old/report', ('--fuzzy-tree-extended', f'--filter=merge {rules}'), 0),
        ('perdir-hit', 'old/report', ('--fuzzy-tree-extended', '-F'), 0),
    ):
        dest = context.scratch / label
        put(dest / candidate, original, stamp - 60, 0o600)
        if label == 'perdir-hit':
            (dest / '.rsync-filter').write_text('- /old/\n')
        log = run(dest, filtered_src, *options)
        expect_stats(log, len(updated), matched)
        if (dest / entry).read_bytes() != updated:
            test_fail(f'{label}: wrong output')

    # Legacy zlib compression and --inplace remain usable with extended.
    for label, options in (('zlib', ('--fuzzy-tree-extended', '-z')),
                           ('zlib-choice', ('--fuzzy-tree-extended', '--compress-choice=zlib'))):
        dest = context.scratch / label
        put(dest / old_entry, original, stamp - 60, 0o600)
        log = run(dest, src, *options)
        expect_stats(log, len(updated), unchanged)
        if (dest / entry).read_bytes() != updated:
            test_fail(f'{label}: wrong output')
    dest = context.scratch / 'inplace-tree-basis'
    put(dest / old_entry, original, stamp - 60, 0o600)
    log = run(dest, src, '--fuzzy-tree-extended', '--inplace')
    expect_stats(log, len(updated), unchanged)
    if (dest / entry).read_bytes() != updated:
        test_fail('--fuzzy-tree-extended --inplace produced wrong output')

    # Confined receiver still finds the tree basis under its root.
    root = context.scratch / 'confined-extended'
    confined_src = root / 'source'
    confined_dest = root / 'dest'
    put(confined_src / entry, updated, stamp, 0o640)
    put(confined_dest / old_entry, original, stamp - 60, 0o600)
    log = run(confined_dest, confined_src, '--fuzzy-tree-extended', f'--confine-root={root}')
    expect_stats(log, len(updated), unchanged)
    if (confined_dest / entry).read_bytes() != updated:
        test_fail('confined extended transfer produced wrong output')

    # Extended matching: case-insensitive basename without an exact-size
    # adjacent name; the extended matcher should find it.
    case_src = context.scratch / 'case-src'
    case_dest = context.scratch / 'case-dest'
    put(case_src / 'new/ABC.bin', updated, stamp, 0o640)
    put(case_dest / 'old/abc.bin', original, stamp - 60, 0o600)
    log = run(case_dest, case_src, '--fuzzy-tree-extended')
    expect_stats(log, len(updated), unchanged)

    # --no-fuzzy-tree-extended restores the merged read-only behavior:
    # filters are refused and same-parent matching is not used.
    dest = context.scratch / 'baseline-filter'
    put(dest / old_entry, original, stamp - 60, 0o600)
    result = run_rsync('-a', '--no-whole-file', '--fuzzy-tree',
                       '--no-fuzzy-tree-extended', '--exclude=/unused/',
                       f'{src}/', f'{dest}/', capture_output=True, check=False)
    if (not result.returncode
            or '--fuzzy-tree cannot be combined with filters, --files-from or directory markers'
            not in result.stderr):
        test_fail(f'baseline filter was not refused: {result.stderr}')

    same_parent_src = context.scratch / 'same-parent-src'
    same_parent_dest = context.scratch / 'same-parent-dest'
    put(same_parent_src / entry, updated, stamp, 0o640)
    put(same_parent_dest / 'new/report.previous', original, stamp - 60, 0o600)
    log = run(same_parent_dest, same_parent_src,
              '--fuzzy-tree', '--no-fuzzy-tree-extended', '--no-whole-file')
    expect_stats(log, len(updated), 0)

    # --fuzzy-tree-link implies the extended gate; disabling extended while
    # requesting link is refused.
    result = run_rsync('-a', '--fuzzy-tree-link', '--no-fuzzy-tree-extended',
                       f'{src}/', f'{context.scratch}/link-gate/',
                       capture_output=True, check=False)
    if (not result.returncode
            or '--fuzzy-tree-link requires --fuzzy-tree-extended' not in result.stderr):
        test_fail(f'link gate conflict was not refused: {result.stderr}')


if __name__ == '__main__':
    run(test)
