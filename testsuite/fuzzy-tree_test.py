#!/usr/bin/env python3
"""Tests for --fuzzy-tree (Debian/Ubuntu Python test-suite form)."""

import re
import shutil

from rsyncfns import (
    SCRATCHDIR, assert_not_exists, assert_same, make_data_file, makepath,
    rmtree, run_rsync, test_fail,
)

SRC = SCRATCHDIR / 'fuzzy-tree-src'
DST = SCRATCHDIR / 'fuzzy-tree-dst'
OLD = 'old-dir/big.dat'
NEW = 'new-dir/big.dat'
SIZE = 200_000


def setup():
    rmtree(SRC)
    rmtree(DST)
    makepath(SRC / 'new-dir', DST / 'old-dir')
    make_data_file(SRC / NEW, SIZE)
    shutil.copy2(SRC / NEW, DST / OLD)


def literal_bytes(out):
    m = re.search(r'Literal data:\s*([\d,]+)', out)
    if not m:
        test_fail(f"could not parse --stats output:\n{out}")
    return int(m.group(1).replace(',', ''))


def run(*opts):
    return run_rsync('-a', '--no-whole-file', '--fuzzy-tree', '--info=copy1',
                     '--stats', '-vv', *opts, f'{SRC}/', f'{DST}/',
                     capture_output=True)


want = f'found tree basis: {OLD} => {NEW}'

# Cross-directory move without --delete: basis used, old file unchanged.
setup()
proc = run()
if want not in proc.stdout or literal_bytes(proc.stdout) != 0:
    test_fail(f"move basis not used:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file')
assert_same(DST / OLD, SRC / NEW, label='old file must not be modified')
assert_not_exists(DST / '.~tmp~', label='leftover staging dir')

# Coincidental match with different content: old file still untouched.
setup()
(DST / OLD).write_bytes(b'X' * SIZE)
shutil.copystat(SRC / NEW, DST / OLD)
proc = run()
if want not in proc.stdout:
    test_fail(f"coincidental move not reported:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='new file content')
if (DST / OLD).read_bytes() != b'X' * SIZE:
    test_fail('old destination file was modified in place without --delete')

# --delete-before: hard-link basis path, old file deleted.
setup()
proc = run('--delete-before')
if want not in proc.stdout or literal_bytes(proc.stdout) != 0:
    test_fail(f"basis not used with --delete-before:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --delete-before')
assert_not_exists(DST / OLD, label='old file should be deleted')

# --delete-after with --backup: backup must contain the original bytes.
setup()
(DST / OLD).write_bytes(b'Y' * SIZE)
shutil.copystat(SRC / NEW, DST / OLD)
bak = SCRATCHDIR / 'fuzzy-tree-backup'
rmtree(bak)
proc = run('--delete-after', '--backup', f'--backup-dir={bak}')
if want not in proc.stdout:
    test_fail(f"move not detected with --delete-after:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --delete-after')
if not (bak / OLD).is_file() or (bak / OLD).read_bytes() != b'Y' * SIZE:
    test_fail('backup captured the modified basis instead of the original')

# --checksum: matching by whole-file checksum.
setup()
proc = run('--checksum')
if want not in proc.stdout or literal_bytes(proc.stdout) != 0:
    test_fail(f"move not detected/used with --checksum:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --checksum')

# Moved and edited: name similarity supplies a basis.
rmtree(SRC)
rmtree(DST)
makepath(SRC / 'new-dir', DST / 'old-dir')
make_data_file(SRC / NEW, SIZE)
data = bytearray((SRC / NEW).read_bytes())
data[SIZE // 2:SIZE // 2 + 100] = b'q' * 100
(SRC / NEW).write_bytes(data)
shutil.copy2(SRC / NEW, DST / OLD)
old_data = bytearray((DST / OLD).read_bytes())
old_data[SIZE // 2:SIZE // 2 + 100] = b'r' * 100
(DST / OLD).write_bytes(old_data)
shutil.copystat(SRC / NEW, DST / OLD)
proc = run()
if want not in proc.stdout:
    test_fail(f"moved+edited file did not use a tree basis:\n{proc.stdout}")
if literal_bytes(proc.stdout) >= SIZE // 2:
    test_fail(f"delta did not engage for moved+edited file:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved and edited file')

# --inplace conflict.
setup()
proc = run_rsync('-a', '--fuzzy-tree', '--inplace', f'{SRC}/', f'{DST}/',
                 check=False, capture_output=True)
if proc.returncode == 0 or 'fuzzy-tree' not in proc.stdout + proc.stderr:
    test_fail('--fuzzy-tree --inplace should be rejected with a clear error')

print('fuzzy-tree: whole-tree basis, safety and delete interactions verified')
