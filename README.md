# fsmeta

Use when a macOS tool needs a reusable, metadata-only directory walk: bulk
`getattrlistbulk(2)` entry reads, allocated-size totals for regular files,
walk-local hard-link deduplication, symlinks counted but never followed, and
unreadable paths named — with exclusions and limits supplied by the caller.

Status: **v0.1.0** (Blood 0.0.28, macOS arm64). L2 effect adapter: macOS
libSystem FFI only (`getattrlistbulk`), no C sources, no frameworks, no
dependencies, no scan policy. Platform: **macOS only**.

## Contract

Everything lives in `namespace fsmeta`, single source file `src/fsmeta.blood`.
The package manifest is:

```blood
Package {
    name: "fsmeta"
    version: "0.1.0"
    ffi: Ffi { symbols: ["getattrlistbulk"] }
}
```

### Extern service and FFI layout

```blood
/// struct attrlist from <sys/attr.h>: 2 + 2 + 4*5 = 24 bytes.
@repr(C)
@derive(Copy)
pub struct AttrList {
    bitmapcount: u16
    reserved: u16
    commonattr: u32
    volattr: u32
    dirattr: u32
    fileattr: u32
    forkattr: u32
}

/// Raw getattrlistbulk(2) entry point from libSystem.
pub shareable extern service Sys {
    fn getattrlistbulk(dirfd: i32, alist: AttrList, mut buf: [u8], options: u64) -> i32 fails { std.os.Errno } = "getattrlistbulk"
}
```

`getattrlistbulk` is linked directly from libSystem; no C shim or framework is
needed (`ffi: Ffi { symbols: ["getattrlistbulk"] }`). The walker passes
`bitmapcount = 5`, requests common attributes
`ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_ERROR | ATTR_CMN_NAME | ATTR_CMN_DEVID |
ATTR_CMN_OBJTYPE | ATTR_CMN_FILEID` and file attributes
`ATTR_FILE_LINKCOUNT | ATTR_FILE_ALLOCSIZE`, with options `0`.

Verified record layout (Blood 0.0.28, macOS arm64, fixture probe):

```text
u32 length; attribute_set_t returned (20 B: common, vol, dir, file, fork);
[u32 error, only when the returned common bitmap has ATTR_CMN_ERROR];
attrreference name (8 B: i32 offset from this field, u32 length incl. NUL);
u32 devid; u32 objtype; u64 fileid;
[u32 linkcount, only when returned fileattr has ATTR_FILE_LINKCOUNT];
[i64 allocsize, only when returned fileattr has ATTR_FILE_ALLOCSIZE];
name bytes.
```

The returned attribute bitmap at record offset 4 is authoritative: fields are
present only when their returned bit is set (directories return `fileattr = 0`
and carry no link count or alloc size). `attrreference` name offsets are
relative to the reference field itself. Names decode as UTF-8 lossily.

### Public types

```blood
@derive(Copy, Eq, std.Json)
pub struct WalkLink {
    dev: u64 = 0
    fileid: u64 = 0
    alloc: u64 = 0
}

@derive(Copy)
pub struct WalkOpts {
    shallow: bool = false
    max_depth: u64 = 400
    buf_size: u64 = 262144
    max_errs: u64 = 24
    exclude: Option<fn(str, str) -> bool> = .None
}

pub struct BulkOut {
    files: u64 = 0
    dirs: u64 = 0
    links: u64 = 0
    others: u64 = 0
    bytes: u64 = 0
    dup_bytes: u64 = 0
    dup_files: u64 = 0
    open_errors: u64 = 0
    open_denied: u64 = 0
    entry_errors: u64 = 0
    bulk_errors: u64 = 0
    excluded: u64 = 0
    failed: bool = false
    errs: Vec<str> = []
    ml: Vec<WalkLink> = []
}
```

### Public API

```blood
pub fn walk_root(root: str, opts: WalkOpts) -> BulkOut needs { std.sys.Fs, fsmeta.Sys }
pub fn walk(root: str) -> BulkOut needs { std.sys.Fs, fsmeta.Sys }
pub fn version() -> str
```

`walk(root)` is `walk_root(root, WalkOpts {})`.

### Field meanings

| Field | Meaning |
| --- | --- |
| `files` | Regular-file entries seen, including duplicate hard-link entries. |
| `dirs` | The root when it was listed (first successful bulk call), plus every directory entry seen in a listed directory — including child directories not opened because of `shallow`, `max_depth`, or an open failure. |
| `links` | Symlink entries seen (never followed). |
| `others` | Entries of any other object type (fifo, socket, device, …). |
| `bytes` | Sum of `ATTR_FILE_ALLOCSIZE` of regular files, each hard-linked inode counted once per walk. |
| `dup_bytes`, `dup_files` | Allocated bytes and entry count skipped because `(dev, inode)` was already counted in this walk. |
| `open_errors`, `open_denied` | Directories whose open failed; `open_denied` is the `.Denied` subset. |
| `entry_errors` | Entries whose returned metadata carried a non-zero error. |
| `bulk_errors` | Failed `getattrlistbulk` calls (including a root that opens but is not a directory). |
| `excluded` | Entries skipped by the caller's `exclude` predicate. |
| `failed` | Root-level failure for a non-permission reason: root open failed with a kind other than `.Denied`, or a bulk call on the root failed. A denied root is `open_denied` but not `failed`. |
| `errs` | Named unreadable paths/entries, capped at `max_errs` lines (see format below). |
| `ml` | Multi-link inodes whose first occurrence was counted by this walk. |

### Walk options (injected exclusions and limits)

| Field | Default | Behaviour |
| --- | --- | --- |
| `shallow` | `false` | List only the root's immediate entries. Child directory entries are still counted in `dirs`, but none are opened. |
| `max_depth` | `400` | Deepest directory depth that may be opened and listed; the root is depth `0`. Directory entries seen at the limit are counted in `dirs`; their entries are not read. |
| `buf_size` | `262144` | Size of the single buffer reused for every `getattrlistbulk` call in the walk. `0` selects the default `262144`. The buffer must fit at least one record; an explicit size too small for the next entry makes that call fail and is counted in `bulk_errors` (`failed` if it is the root call). |
| `max_errs` | `24` | Maximum number of lines retained in `errs`; `0` retains none. Counters are unaffected. |
| `exclude` | `.None` | Predicate `fn(str, str) -> bool` called as `(parent_dir, entry_name)` for each well-formed entry before classification. Returning `true` skips the entry entirely: it increments only `excluded`, enters no other bucket, and a skipped directory is never opened. `.None` disables exclusions. |

### Error line formats

- Open failure: `"unreadable path: <dir>"` — increments `open_errors` (and
  `open_denied` for permission denials).
- Bulk failure: `"unreadable path: <dir>"` — increments `bulk_errors`; sets
  `failed` when the failing call is in the root directory.
- Entry metadata error: `"unreadable entry: <dir>/<name>"` when the entry name
  was returned, otherwise `"unreadable entry in <dir>"` — increments
  `entry_errors`.

## Guarantees

- **Bulk metadata only.** Entries come from `getattrlistbulk(2)`; the walker
  never opens a regular file and never reads file content, extended
  attributes, or directory payloads. A regular file with mode `000` is still
  counted from its metadata.
- **Allocated bytes.** `bytes` is the sum of `ATTR_FILE_ALLOCSIZE` for regular
  files (block-allocated size, not logical `st_size`); zero-byte files add `0`.
  Directory allocation, symlink allocation, and other object types are not
  summed.
- **Hard-link dedup by `(dev, inode)`.** For a regular-file entry with
  `linkcount > 1` and `fileid != 0`, the key is the pair `(devid, fileid)`. The
  first occurrence in the walk adds its alloc size to `bytes` and is recorded
  in `ml` as `WalkLink { dev, fileid, alloc }`; later occurrences add to
  `dup_bytes`/`dup_files` only. Duplicate entries still increment `files`.
  `ml` is walk-local: callers merging walks can drop repeated `(dev, fileid)`
  keys and subtract the saved `alloc` each time. Entries with link count 1 are
  never put in `ml`.
- **Symlinks are never followed inside the tree.** A symlink entry
  (`OBJ_VLNK`) increments `links` and is never opened, stat'ed, or descended
  into, whether its target is a file, a directory inside the tree, or a
  directory outside the tree. The caller-supplied root path itself is opened as
  given (e.g. a macOS `/tmp/...` path or a deliberate symlink root is resolved
  by the OS when opened); the guarantee applies to every entry discovered
  beneath it.
- **Unreadable leaves are named.** Directories that cannot be opened are named
  in `errs` and counted in `open_errors`; metadata errors are named per entry.
  Line count is capped by `max_errs`, never the counters.
- **One walk, one buffer, one map.** `walk_root` allocates the buffer once and
  reuses it across all directories; each directory's descriptor is closed
  before descending (depth-first, low fd pressure). Hard-link state is a fresh
  map per `walk_root` call.
- **Plain result.** `BulkOut` contains no handles and can cross task/process
  boundaries when the caller serializes it (`WalkLink` derives `std.Json`).
- **Deterministic counters** for a fixed tree and options; `getattrlistbulk`
  record order is filesystem-dependent, which changes only which hard-link
  occurrence is "first" in `ml`, not the totals.

## Limits

- **macOS only.** `getattrlistbulk(2)` is a Darwin libSystem call; the package
  declares the symbol in `ffi: Ffi { symbols: ["getattrlistbulk"] }` and will
  not link or run elsewhere.
- **Root path is opened, not vetted.** The walker does no root `lstat`; a
  missing path, a regular file, or a symlink root is handled by `open(2)` and
  the bulk call (file root → `bulk_errors` + `failed`, denied root →
  `open_denied` without `failed`).
- **No mount-boundary or loop protection beyond not following symlinks.**
  Callers that cross volumes must decide about mount points themselves (there
  is no device filter). Deep trees are bounded by `max_depth` (default 400)
  and use recursion; very deep explicit limits consume stack.
- **One thread, no parallelism, no caching.** No rescan cache, TTL, process
  pool, scheduling, or cross-root alias table; callers compose multiple
  `walk_root` calls and dedupe `ml` by `(dev, fileid)` themselves.
- **Exclusion callback is a plain function pointer.** It may not capture
  variables, use services, or fail (`fn(str, str) -> bool`); use a named
  function or captureless closure and pass config through other opts if
  needed. The callback receives the parent path and entry name as borrowed
  strings; when set, each entry's name is decoded with `std.text.from_utf8_lossy`
  for the call (one allocation per entry). When `.None`, no exclusion strings
  are built. The callback runs for well-formed entries only, not for entries
  whose metadata carried an error.
- **Entry errors don't abort the directory.** An entry with a metadata error
  increments `entry_errors` and is skipped; the rest of the batch continues.
  A bulk failure stops that directory (counted in `bulk_errors`), keeping
  whatever entries were already counted.
- **Names are lossy UTF-8.** Non-UTF-8 entry names pass through
  `std.text.from_utf8_lossy` for `errs`, `exclude`, and child paths.
- **No metadata beyond the listed attributes:** no timestamps, ownership,
  modes, xattrs, ACLs, clone/file flags, or logical `DATALENGTH`; `ATTR_CMN_DEVID`
  is a 32-bit volume device id returned by the kernel while `WalkLink.dev` is
  widened to `u64`.
- **Errors are strings, not typed failures.** `walk_root` returns `BulkOut` and
  never fails once called; inspect counters/`errs`/`failed`.

## Non-goals

- No Curfew scan policy or vocabulary: no residue/verdict classification, no
  witness, no disk-UI records, no hung-cache path lists, no `du` fallback, no
  process pools, no scan scheduling or caching.
- No cross-walk aggregation or alias resolution (callers merge `BulkOut`s and
  dedupe `ml` by `(dev, fileid)`).
- No content reading, hashing, copying, deletion, symlink following, or
  directory-size (`st_size`) accounting.
- No cross-platform filesystem backend (Linux/Windows walkers belong to a
  separate library or the caller).

## Consumers

Current consumer: the **Curfew** app's scan package (`curfew.scan`), extracted
from its `bulk.blood` walker so disk size measurement and any future
metadata-accounting tool share one generic implementation. Curfew keeps its
own policy (which roots to walk, exclusions, hung-cache lists, `du` fallback,
cross-walk merge by `fileid`, UI vocabulary) outside this library.

Intended reuse: any macOS Plasma tool that needs metadata-only directory sizes
or entry counts. A named second consumer is **not required** for this library
(owner ruling, 2026-12-31); add consumers as they adopt it.

### Consumer requirements (FFI + providers)

An app/test root that calls `fsmeta.walk` / `fsmeta.walk_root` needs the FFI
symbol grant on its dependency and must provide the `fsmeta.Sys` service,
because the library's `getattrlistbulk` symbol is not linked transitively
through another package:

```blood
// consumer package.blood
Dep { name: "fsmeta", allow_ffi: true }
ffi: Ffi { symbols: ["getattrlistbulk"] }
```

```blood
// every root (main or test block) that reaches the walker
provide { std.sys.Host, fsmeta.Sys } {
    let out = fsmeta.walk_root("/some/directory".clone(), fsmeta.WalkOpts {})
}
```

## Example

```blood
namespace demo

fn skip_build_cache(parent: str, name: str) -> bool {
    let _ = parent
    name == "build".clone()
}

pub fn walk_once(dir: str) -> u64 needs { std.sys.Fs, fsmeta.Sys } {
    let opts = fsmeta.WalkOpts {
        max_depth: 64u64,
        max_errs: 8u64,
        exclude: .Some(skip_build_cache),
    }
    let out = fsmeta.walk_root(dir, opts)
    if out.failed { return 0u64 }
    out.bytes
}
```

Callers run under `provide { std.sys.Host, fsmeta.Sys } { ... }` (the walker
needs `std.sys.Fs` for `open`/`close`, and `fsmeta.Sys` for the bulk call).

## Testing

From the `fsmeta` repo directory:

```sh
~/.blood/bin/blood check .
BLOOD_NO_VERDICT_CACHE=1 ~/.blood/bin/blood test .
```

The suite (`tests/fsmeta_tests.blood`, 6 tests) builds a fresh boundary
fixture in a `TempDir` — nested directories, regular files of known sizes
(0, 1, 2048, 3000, 4096, 5000, 8192 bytes), a three-name hard-link group, a
chmod-000 regular file, an unreadable (chmod-000) directory leaf, three
symlinks (file target inside, directory target outside the root, dangling),
and an outside directory with a 65536-byte file — restores permissions before
the `TempDir` closes, and compares `BulkOut` against the independent Python
oracle in `tests/fixtures/oracle.py`. No test scans the real home directory or
host filesystem; every walk is a `TempDir` fixture.

Fixture provenance, sizes, expected totals, and the oracle command are in
[`tests/fixtures/NOTES.md`](tests/fixtures/NOTES.md).
