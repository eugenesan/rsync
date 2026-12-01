#!/usr/bin/env python3
"""Tests for --fuzzy-tree.

A source file that exists elsewhere in the destination tree under another
name should be used as a delta basis.  The data is always verified by the
delta algorithm, and a destination file that is not deleted must never be
modified in place (it may share an inode with the staged basis).
"""

import re
import shutil

from harness import metadata
from harness.environment import SCRATCHDIR
from harness.filesystem import assert_not_exists, assert_same, make_data_file, makepath, rmtree
from harness.results import test_fail
from harness.rsync import run_rsync

metadata(transports={'pipe'})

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

# 1. Cross-directory move without --delete: basis found, old file unchanged.
setup()
proc = run()
if want not in proc.stdout:
    test_fail(f"--fuzzy-tree did not report the move:\n{proc.stdout}")
if literal_bytes(proc.stdout) != 0:
    test_fail(f"alternate basis was not used:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file')
assert_same(DST / OLD, SRC / NEW, label='old file must not be modified')
assert_not_exists(DST / '.~tmp~', label='leftover staging dir')

# 2. The old file can have different content; it must still be left alone.
setup()
(DST / OLD).write_bytes(b'X' * SIZE)
shutil.copystat(SRC / NEW, DST / OLD)
proc = run()
if want not in proc.stdout:
    test_fail(f"move with a coincidental match not reported:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='new file content')
if (DST / OLD).read_bytes() != b'X' * SIZE:
    test_fail('the old destination file was modified in place without --delete')

# 3. --delete-before: cheap hard-link path, old file deleted.
setup()
proc = run('--delete-before')
if want not in proc.stdout or literal_bytes(proc.stdout) != 0:
    test_fail(f"move basis not used with --delete-before:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --delete-before')
assert_not_exists(DST / OLD, label='old file should be deleted')
assert_not_exists(DST / '.~tmp~', label='leftover staging dir')

# 4. --delete-after with --backup: the backup must hold the original content.
setup()
(DST / OLD).write_bytes(b'Y' * SIZE)
shutil.copystat(SRC / NEW, DST / OLD)
bak = SCRATCHDIR / 'fuzzy-tree-backup'
rmtree(bak)
proc = run('--delete-after', '--backup', f'--backup-dir={bak}')
if want not in proc.stdout:
    test_fail(f"move not detected with --delete-after:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --delete-after')
# The old path is gone from the destination root; its backup was written
# before the delta and must still contain Y, not the new source content.
if not (bak / OLD).is_file() or (bak / OLD).read_bytes() != b'Y' * SIZE:
    test_fail('backup captured the modified basis instead of the original file')

# 5. --checksum selects by whole-file checksum, not mtime.
setup()
proc = run('--checksum')
if want not in proc.stdout or literal_bytes(proc.stdout) != 0:
    test_fail(f"move not detected/used with --checksum:\n{proc.stdout}")
assert_same(DST / NEW, SRC / NEW, label='moved file with --checksum')

# 6. Moved and edited file: name similarity supplies a basis.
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

# 7. Conflict with --inplace.
setup()
proc = run_rsync('-a', '--fuzzy-tree', '--inplace',
                 f'{SRC}/', f'{DST}/', check=False, capture_output=True)
if proc.returncode == 0 or 'fuzzy-tree' not in proc.stdout + proc.stderr:
    test_fail('--fuzzy-tree --inplace should be rejected with a clear error')

# 8. Without the option there is no tree basis.
setup()
proc = run_rsync('-a', '--no-whole-file', '--info=copy1', '--stats', '-vv',
                 f'{SRC}/', f'{DST}/', capture_output=True)
if 'found tree basis' in proc.stdout:
    test_fail(f"tree basis reported without the option:\n{proc.stdout}")

print('fuzzy-tree: whole-tree basis, safety and delete interactions verified')
