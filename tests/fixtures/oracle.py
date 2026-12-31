#!/usr/bin/env python3
"""Independent oracle for the fsmeta fixture tree (Python stdlib, no third-party deps).

Builds the same tree the Blood tests build in a TempDir, then computes the
expected metadata totals WITHOUT reading file contents:

- walks with os.scandir (no symlink following),
- counts a directory when it is listed, plus every directory entry seen in a
  listed directory (so a created-but-unopened child still counts),
- sums st_blocks * 512 (allocated bytes) of regular files, deduping hard links
  by (st_dev, st_ino) walk-locally,
- records symlink entries as links and never follows them,
- names unreadable directories ("unreadable path: <path>").

Run: python3 tests/fixtures/oracle.py
Outputs a JSON document with the expected BulkOut fields for each mode the
Blood test suite asserts, plus the per-entry metadata table for the NOTES.
"""
import json
import os
import stat
import sys
import tempfile


def plant(path, size):
    with open(path, "wb") as f:
        if size:
            f.write(b"A" * size)


def make_fixture(base):
    tree = os.path.join(base, "tree")
    outside = os.path.join(base, "outside")
    os.makedirs(tree)
    os.makedirs(os.path.join(tree, "dir_a", "dir_a1"))
    os.makedirs(os.path.join(tree, "dir_b"))
    os.makedirs(os.path.join(tree, "locked"))
    os.makedirs(outside)

    plant(os.path.join(tree, "top_zero.bin"), 0)
    plant(os.path.join(tree, "top_small.bin"), 1)
    plant(os.path.join(tree, "top_4k.bin"), 4096)
    plant(os.path.join(tree, "top_5k.bin"), 5000)
    plant(os.path.join(tree, "no_read.bin"), 2048)
    plant(os.path.join(tree, "dir_a", "a_8k.bin"), 8192)
    plant(os.path.join(tree, "dir_a", "dir_a1", "a1_3000.bin"), 3000)
    plant(os.path.join(tree, "dir_a", "dir_a1", "a1_empty.bin"), 0)
    plant(os.path.join(outside, "outside_big.bin"), 65536)

    # hard-link group: three names, one inode (linkcount 3)
    os.link(os.path.join(tree, "top_4k.bin"), os.path.join(tree, "dir_a", "third_4k.bin"))
    os.link(os.path.join(tree, "top_4k.bin"), os.path.join(tree, "dir_b", "hard_4k.bin"))

    # symlink entries: to a file inside, to a dir outside, and dangling
    os.symlink(os.path.join(tree, "top_5k.bin"), os.path.join(tree, "link_file"))
    os.symlink(outside, os.path.join(tree, "link_dir"))
    os.symlink(os.path.join(tree, "missing_target"), os.path.join(tree, "link_dangling"))

    # unreadable leaves: a chmod-000 directory and a chmod-000 regular file
    os.chmod(os.path.join(tree, "locked"), 0o000)
    os.chmod(os.path.join(tree, "no_read.bin"), 0o000)
    return tree, outside


def restore(base):
    tree = os.path.join(base, "tree")
    for p in (os.path.join(tree, "locked"), os.path.join(tree, "no_read.bin")):
        if os.path.exists(p):
            os.chmod(p, 0o700 if os.path.isdir(p) else 0o600)


def walk(root, shallow=False, max_depth=400, max_errs=24, exclude=None):
    out = {
        "files": 0, "dirs": 0, "links": 0, "others": 0,
        "bytes": 0, "dup_bytes": 0, "dup_files": 0,
        "open_errors": 0, "open_denied": 0, "entry_errors": 0,
        "bulk_errors": 0, "excluded": 0, "failed": False,
        "errs": [], "ml": [],
    }
    seen = {}
    excluded = exclude or (lambda parent, name: False)

    def note(line):
        if len(out["errs"]) < max_errs:
            out["errs"].append(line)

    def visit(direction, depth):
        try:
            it = os.scandir(direction)
        except PermissionError:
            out["open_errors"] += 1
            out["open_denied"] += 1
            note("unreadable path: " + direction)
            return
        except OSError:
            out["open_errors"] += 1
            if depth == 0:
                out["failed"] = True
            note("unreadable path: " + direction)
            return
        if depth == 0:
            # The root is never listed as an entry by a parent. Child
            # directories are counted below when their entry is seen.
            out["dirs"] += 1
        children = []
        with it:
            for de in it:
                name = de.name
                if excluded(direction, name):
                    out["excluded"] += 1
                    continue
                full = os.path.join(direction, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    out["entry_errors"] += 1
                    note("unreadable entry: " + full)
                    continue
                mode = st.st_mode
                if stat.S_ISREG(mode):
                    out["files"] += 1
                    alloc = st.st_blocks * 512
                    key = (st.st_dev, st.st_ino)
                    if st.st_nlink > 1 and st.st_ino != 0:
                        if key in seen:
                            out["dup_bytes"] += alloc
                            out["dup_files"] += 1
                        else:
                            seen[key] = True
                            out["bytes"] += alloc
                            out["ml"].append({"dev": st.st_dev, "fileid": st.st_ino, "alloc": alloc})
                    else:
                        out["bytes"] += alloc
                elif stat.S_ISDIR(mode):
                    out["dirs"] += 1
                    if not shallow and depth + 1 <= max_depth:
                        children.append(full)
                elif stat.S_ISLNK(mode):
                    out["links"] += 1
                else:
                    out["others"] += 1
        for child in children:
            visit(child, depth + 1)

    try:
        st = os.lstat(root)
    except OSError:
        st = None
    if st is not None and stat.S_ISDIR(st.st_mode):
        visit(root, 0)
    return out


def entry_table(base):
    tree = os.path.join(base, "tree")
    rows = []
    for cur, dirs, files in os.walk(tree, topdown=True, followlinks=False):
        for name in sorted(dirs + files):
            full = os.path.join(cur, name)
            st = os.lstat(full)
            kind = "file" if stat.S_ISREG(st.st_mode) else (
                "dir" if stat.S_ISDIR(st.st_mode) else (
                    "link" if stat.S_ISLNK(st.st_mode) else "other"))
            rows.append({
                "rel": os.path.relpath(full, tree),
                "kind": kind,
                "size": st.st_size,
                "blocks_bytes": st.st_blocks * 512,
                "nlink": st.st_nlink,
                "dev": st.st_dev,
                "ino": st.st_ino,
            })
    return sorted(rows, key=lambda r: r["rel"])


def skip_fixture(parent, name):
    return name in ("dir_b", "no_read.bin")


def main():
    base = tempfile.mkdtemp(prefix="fsmeta-oracle-")
    try:
        tree, outside = make_fixture(base)
        results = {
            "python": sys.version.split()[0],
            "tree": tree,
            "entries": entry_table(base),
            "default": walk(tree),
            "shallow": walk(tree, shallow=True),
            "max_depth_1": walk(tree, max_depth=1),
            "max_depth_0": walk(tree, max_depth=0),
            "max_errs_0": walk(tree, max_errs=0),
            "exclude_dir_b_no_read": walk(tree, exclude=skip_fixture),
        }
        print(json.dumps(results, indent=2, sort_keys=True))
    finally:
        restore(base)
        import shutil
        shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    main()
