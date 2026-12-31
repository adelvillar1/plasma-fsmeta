# Fixture provenance — fsmeta

`fsmeta` has **no committed binary/fixture files**. Its test fixtures are built
fresh at test time in a `std.r#test.TempDir` (on macOS under the user's
`TMPDIR`, APFS), and the expected numbers were measured with an independent
Python oracle (stdlib only, no third-party packages) that builds the same tree
and walks it with `os.scandir`/`os.lstat` (no symlink following, allocated
bytes = `st_blocks * 512`).

- Oracle script: `tests/fixtures/oracle.py`
- Capture command (repo root):
  `python3 tests/fixtures/oracle.py`
- Captured: 2026-12-31
- Environment: macOS 27.2.1 (arm64), Python 3.13.6, Blood 0.0.28, APFS
  (`st_dev` 16777230 on the capture run; not asserted — tests compare
  `WalkLink.dev`/`fileid` against a live `lstat` of `tree/top_4k.bin`).
- Reproduce the table below by rerunning the oracle. The script restores
  permissions and removes its temporary tree in a `finally` block.

## Fixture tree built by both the oracle and `plant_fixture` in the tests

`base/` is the `TempDir` path. `tree/` is the walked root; `outside/` is a
sibling that must never be walked.

| Relative path (under base) | Kind | Logical bytes | Allocated (`st_blocks*512`) | Notes |
| --- | --- | ---: | ---: | --- |
| `tree/` | dir | 160 | 0 | root; allocation not counted |
| `tree/top_zero.bin` | file | 0 | 0 | |
| `tree/top_small.bin` | file | 1 | 4096 | |
| `tree/top_4k.bin` | file | 4096 | 4096 | hard-link group inode A, nlink 3 |
| `tree/top_5k.bin` | file | 5000 | 8192 | target of `link_file` |
| `tree/no_read.bin` | file | 2048 | 4096 | mode `000` (metadata-only count) |
| `tree/link_file` | symlink | 87 | 0 | → `tree/top_5k.bin` |
| `tree/link_dir` | symlink | 79 | 0 | → `base/outside` |
| `tree/link_dangling` | symlink | 91 | 0 | → `tree/missing_target` |
| `tree/dir_a/` | dir | 160 | 0 | |
| `tree/dir_a/a_8k.bin` | file | 8192 | 8192 | |
| `tree/dir_a/third_4k.bin` | file | 4096 | 4096 | same inode A, nlink 3 |
| `tree/dir_a/dir_a1/` | dir | 128 | 0 | |
| `tree/dir_a/dir_a1/a1_3000.bin` | file | 3000 | 4096 | |
| `tree/dir_a/dir_a1/a1_empty.bin` | file | 0 | 0 | |
| `tree/dir_b/` | dir | 96 | 0 | |
| `tree/dir_b/hard_4k.bin` | file | 4096 | 4096 | same inode A, nlink 3 |
| `tree/locked/` | dir | 64 | 0 | mode `000`; open fails (`EACCES`) |
| `outside/outside_big.bin` | file | 65536 | 65536 | outside root; never counted |

`tree/locked` and `tree/no_read.bin` are set to mode `000` after creation; the
tests restore `locked` to `700` and `no_read.bin` to `600` before the TempDir
closes (both explicitly before assertions and in a `defer` registered after
the TempDir-close defer, so restoration runs first).

The allocated sizes follow APFS 4096-byte allocation granularity on this
volume: 1 → 4096, 2048 → 4096, 3000 → 4096, 4096 → 4096, 5000 → 8192,
8192 → 8192, empty → 0. The test asserts the actual observed values, which is
safe because the fixture is created and walked on the same filesystem in one
test run.

## Recorded oracle totals (asserted by `tests/fsmeta_tests.blood`)

| Mode | files | dirs | links | others | bytes | dup_bytes | dup_files | open_errors | open_denied | entry_errors | bulk_errors | excluded | failed | errs | ml |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `default` (`walk` / `WalkOpts {}`) | 10 | 5 | 3 | 0 | 32768 | 8192 | 2 | 1 | 1 | 0 | 0 | 0 | false | 1 | 1 |
| `shallow: true` | 5 | 4 | 3 | 0 | 20480 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | false | 0 | 1 |
| `max_depth: 1` | 8 | 5 | 3 | 0 | 28672 | 8192 | 2 | 1 | 1 | 0 | 0 | 0 | false | 1 | 1 |
| `max_depth: 0` | 5 | 4 | 3 | 0 | 20480 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | false | 0 | 1 |
| `max_errs: 0` | 10 | 5 | 3 | 0 | 32768 | 8192 | 2 | 1 | 1 | 0 | 0 | 0 | false | 0 | 1 |
| `exclude: skip dir_b + no_read.bin` | 8 | 4 | 3 | 0 | 28672 | 4096 | 1 | 1 | 1 | 0 | 0 | 2 | false | 1 | 1 |

- `errs[0]` is `"unreadable path: <tree>/locked"` in every mode with errors
  retained.
- `ml[0]` is the three-link inode (`alloc = 4096`); the test asserts
  `ml.len() == 1`, `alloc == 4096`, and that `dev`/`fileid` equal the `lstat`
  `dev`/`inode` of `tree/top_4k.bin` (runtime values, not fixed constants).
- `base`/`outside` paths are absolute TempDir paths and are not asserted;
  only `tree`-relative behavior and line format are compared.

### Additional option checks (same fixture)

- `buf_size: 256` — forces several `getattrlistbulk` batches per directory;
  totals must equal `default` (asserted).
- `buf_size: 0` — selects the default 262144 buffer; totals equal `default`
  (asserted).
- `buf_size: 64` — too small for the first record (the probe measured `-34`,
  ERANGE, for a 64-byte buffer), so the root bulk call fails: `files = 0`,
  `dirs = 0`, `bytes = 0`, `bulk_errors = 1`, `failed = true`, `errs[0] =
  "unreadable path: <tree>"` (asserted).
- Closure exclusion predicate `{ parent, name => parent.ends_with("/dir_a")
  && name == "a_8k.bin" }` — excludes one file: `excluded = 1`, `files = 9`,
  `dirs = 5`, `links = 3`, `bytes = 24576`, `dup_files = 2`, `dup_bytes = 8192`
  (asserted).
- Missing root, regular-file root, chmod-000 root — behavior asserted without
  oracle numbers (counters and named error lines only).

## FFI layout evidence (fixture probe)

Before implementing, a throwaway Blood probe in
`~/.hermes/cache/scratch/fsmeta-spike` linked `getattrlistbulk` from libSystem
with `ffi: Ffi { symbols: ["getattrlistbulk"] }` and dumped raw records for a
fixture with files of 0/1/4096/4097 bytes, a subdirectory, a two-name hardlink,
a symlink, and an empty file. For the hard-linked 4096-byte file the record was
72 bytes: `len=72; returned common=0x8200000B (RETURNED_ATTRS|FILEID|OBJTYPE|
DEVID|NAME); fileattr=0x5 (LINKCOUNT|ALLOCSIZE); dev=16777230; objtype=1;
fileid=445554475; linkcount=2; allocsize=4096; name at offset 40`. A directory
record was 56 bytes with `fileattr=0`, confirming the returned bitmap controls
field presence. `ATTR_CMN_ERROR` (`0x20000000`) was not set in the returned
common bitmap for healthy entries, so the error field is present only when the
returned bitmap reports it. The same probe measured `getattrlistbulk` first
returns for 12 small files with buffer sizes 64/128/256/512/1024: `-34`
(ERANGE), `1`, `3`, `6`, `12` records — the basis for the `buf_size: 64` and
`buf_size: 256` test cases.
