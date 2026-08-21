# Sync engines and content-addressed stores as prior art for durable identity

Adversarial review of the tools that have spent the longest on change detection
and file identity: **rclone**, **Syncthing**, **Perkeep**, **git-annex**,
**FSCrawler**, **Norconex**, and **Nextcloud/OpenCloud**.

The question is not "do they do AI" (they mostly don't). It is: *how do mature
sync engines solve identity and change detection, and what should we copy?*

Method: source read at a pinned commit, paths cited. Docs cited by URL. Where a
claim is inference rather than code, it says so.

| Repo | Commit read | Date |
|---|---|---|
| rclone/rclone | `64ab1ac32260238eefca3c61327f5faf1c6e106f` | 2026-08-17 |
| syncthing/syncthing | `38ac58c82e50acba382ed1070710c7c5f984257d` | 2026-08-20 |
| perkeep/perkeep | `9406ea272705d1f8f63c9b2ed31274962c30e3e1` | 2026-01-31 |
| dadoonet/fscrawler | `dbbf155044f2` | 2026-08-21 |
| Norconex/crawler | `2eac45b8` (unreleased **V4**) | 2026-08-20 |
| nextcloud/server, nextcloud/context_chat_backend | HEAD | 2026-08-21 |
| opencloud-eu/opencloud | HEAD | 2026-08-21 |

**git-annex is the one exception: documentation only.** The upstream Haskell
repo refused a shallow clone (`dumb http transport does not support shallow
capabilities`) and a filtered clone exceeded the time budget, so §4 cites
maintainer-written doc pages by URL rather than source. Mechanism descriptions
there are detailed and trustworthy; the *absence* of a caveat in §4 is
unverified.

Norconex V4 is work-in-progress; the V3 `CrawlDocRecord` / `DataStore`
abstraction no longer exists at the commit read, and a V3 tag was not checked
out.

---

## 1. rclone

The headline: **rclone is deliberately stateless, and its identity model is
"the path is the identity".** Everything else is a bolt-on around that choice.
This is the single most important thing to understand before considering rclone
as a connector layer.

### A1 — How does rclone decide two files are the same file?

It doesn't, as a rule. The unit of identity in `rclone sync` is the **remote
path** (`fs.Object.Remote()`). The march (`fs/march/march.go`) walks source and
destination in lockstep, sorted by path, and classifies each path as
src-only / dst-only / both. Two files at different paths are, by construction,
two different files.

Change detection for a path present on both sides is `operations.Equal` in
`fs/operations/operations.go`: size, then modtime within the modify window,
then optionally hash. There is a separate notion for "has this object changed
since I last looked at it", `fs.Fingerprint` (`fs/fingerprint.go:11`), which
concatenates `size,modtime,hash` into an opaque string:

```go
// Fingerprint produces a unique-ish string for an object.
//
// This is for detecting whether an object has changed since we last
// saw it, not for checking object identity between two different
// remotes - operations.Equal should be used for that.
```

Note the comment is explicit that fingerprint is *not* an identity primitive.
It is used by the VFS cache (`vfs/vfscache/item.go`) to decide whether a cached
file is stale. `fast` mode consults `features.SlowModTime` / `features.SlowHash`
so that on S3 it does not pay a HEAD per object — a nice pattern: *the
capability declaration decides which fields the fingerprint is allowed to
contain.*

**rclone has provider ids and refuses to use them for identity.** `fs.IDer`
(`fs/types.go:166`) is an optional per-object interface, implemented by 30 of
the 70 backends (`grep -rl 'func (o \*Object) ID()' backend/`), including
dropbox, onedrive, drive, box, b2. Where is it consumed? Only four places:

```
fs/operations/lsjson.go:206     — emit "ID" in lsjson output
fs/operations/dedupe.go:82,92   — dedupe display/selection
fs/operations/operations.go:385 — Same()-check guard
cmd/bisync/march.go:244         — helper ID(), and see below
```

The sync engine never reads it. So rclone already collects exactly the signal
our identity engine's tier-1 path depends on, and throws it away. That is not
an oversight — it follows from statelessness: an id is only useful if you
remember it from last time, and rclone by policy does not remember anything.

### A2 — Rename/move detection: `--track-renames`

Mechanism, precisely (`fs/sync/sync.go`):

1. During the march, an object that exists in source but not destination is
   *not* immediately queued for transfer. It is pushed to `trackRenamesCh`
   (`sync.go:1245-1251`) and accumulated in `s.renameCheck`.
2. Objects existing in the destination but not the source accumulate in
   `s.dstFiles` (they are the would-be deletes).
3. After the march completes (`sync.go:967-978`), `makeRenameMap()`
   (`sync.go:849`) builds `map[renameID][]fs.Object` over `dstFiles`.
   Optimisation worth stealing: it first computes the **set of sizes present
   among the src-only candidates** and only hashes destination objects whose
   size is in that set (`sync.go:855-860, 870`). Size is the free pre-filter;
   hashing is the expensive confirm.
4. For each src-only object, `tryRename` (`sync.go:886`) computes the same
   `renameID` and pops a match. On a hit it calls `operations.Move` — a
   **server-side** move on the destination — instead of re-uploading.

`renameID` (`sync.go:774`) is the whole algorithm:

```go
fmt.Fprintf(&builder, "%d", obj.Size())        // always
if renamesStrategy.hash()  { builder … obj.Hash(ctx, s.commonHash) }
if renamesStrategy.leaf()  { builder … path.Base(obj.Remote()) }
// modtime is NOT in the key; it is checked in popRenameMap
```

`--track-renames-strategy` (`parseTrackRenamesStrategy`, `sync.go:750`) is a
bitmask over `hash | modtime | leaf`, with `size` always on and accepted-but-
ignored as a token. Default is `hash`. `modtime` is deliberately *not* part of
the map key, because equality is fuzzy — it is applied as a linear scan inside
`popRenameMap` (`sync.go:820-834`) comparing against `s.modifyWindow`.

**Failure modes, all of them real:**

- **Content edited during the same window ⇒ no match.** The hash key changes, so
  an edit+move degrades to delete+create. This is exactly the tier-3 limitation
  documented in our `architecture.md` §4.3 — rclone has the identical hole, and
  it is unavoidable for any hash-pairing scheme.
- **Silently disabled in four cases** (`sync.go:240-259`): no server-side move
  on the destination; no common hash between src and dst when using the `hash`
  strategy; no modtime support when using `modtime`; not a `sync` (copy/move are
  excluded). It logs at ERROR level and *proceeds without rename tracking* —
  i.e. the failure mode is a silent full re-upload plus delete, not an abort.
- **Ambiguity is resolved arbitrarily.** `renameMap` is `map[string][]fs.Object`
  and `popRenameMap` takes index 0 for the `hash`-only strategy
  (`sync.go:815-846`). With N identical-content files moved in one pass, the
  pairing between old and new paths is arbitrary. For rclone that is harmless
  (the bytes are identical, so any pairing yields a correct destination). **For
  us it is not harmless at all** — we would attach a document's derived history
  and location log to the wrong successor path. Worth stating explicitly in our
  design: *hash pairing with duplicate content is ambiguous, and ambiguity is
  cheap for a byte-mover and expensive for an identity registry.*
- **Memory.** Documented: "it uses extra memory to keep track of all the rename
  candidates" (`docs/content/docs.md:2800`). Both candidate sets are held in RAM.
- **Incompatible with `--no-traverse`** (forced off, `sync.go:268`) and with
  `--delete-before` (fatal error, `sync.go:1359-1361`); it forces
  `DeleteModeAfter` (`sync.go:262-265`).
- **Crypt destinations** cannot use the `hash` strategy at all
  (`docs/content/docs.md:2796`), because the encrypted object's hash is not the
  plaintext hash. Analogue for us: any provider that reports a hash over a
  transformed representation (Google Docs export, Dropbox Paper) cannot
  participate in hash pairing.

Docs: <https://rclone.org/docs/#track-renames>.

### A3 — Folder rename with many descendants

**rclone has no folder-rename detection in `sync`.** `--track-renames` is
strictly per-object. A directory rename with 10 000 descendants produces
10 000 independent hash-pairings, each requiring a hash of the destination
object and a separate server-side `Move` call. Correct, but O(n) API calls and
O(n) hashing where the provider performed one operation.

There *is* a `DirMove` feature (`fs/features.go:81`) and `operations.DirMove`,
but in `fs/sync/sync.go` it is used only by `rclone move` at the top level
(`sync.go:1410-1418`) and by the case-insensitive rename fixup
(`sync.go:1323`). The sync path never infers "this directory moved".

This is where our design is genuinely ahead: phase 0 of `IdentityEngine.apply`
(folder identity + subtree expansion) has no counterpart in rclone. It exists
because we must emit a `Moved` event per descendant *document* while performing
O(1) work — rclone has no per-file durable state to update, so it doesn't need
the concept, but it also pays O(n) provider calls that we don't.

### A4 — What state does rclone persist?

**For `sync`: nothing.** Docs, `docs/content/docs.md:2784`: "`--track-renames`
is stateless like all of rclone's syncs." Both listings are compared in-memory
in a single pass. No database, no cursor, no last-seen table. The consequence is
that rclone can *never* distinguish "deleted" from "was never there" — it only
knows "present on A, absent on B".

Persistent state exists in three places, none of them the sync engine:
- `~/.config/rclone/rclone.conf` — remote configuration only.
- **VFS cache** (`vfs/vfscache/`) — per-item metadata keyed on path, using
  `fs.Fingerprint` to detect staleness.
- **bisync** (`cmd/bisync/`) — the only stateful sync in rclone, below.

### bisync: rclone's stateful engine (the interesting part)

`rclone bisync` keeps two on-disk listings from the previous run and diffs
each side against its own prior listing. Format (`cmd/bisync/listing.go:27-38`):

```
# bisync listing v1 from …
flags <- size -> <- hash -> id <------------ modtime -----------> "<----- remote"
-        3009805 md5:xxxxxx -  2006-01-02T15:04:05.000000000-0700 "12 - Wait.mp3"
```

Read that carefully. **There is a reserved `id` column, and it is written as
`-`.** rclone's only stateful sync engine designed a slot for the provider file
id and left it unfilled — a `bisync.ID(o fs.Object)` helper exists at
`cmd/bisync/march.go:242-249` and is not wired into the listing. Provider ids
are, again, available and unused.

`findDeltas` (`cmd/bisync/deltas.go:150`) classifies each path against the
prior listing into `deltaNew / deltaNewer / deltaOlder / deltaLarger /
deltaSmaller / deltaHash / deltaDeleted`, with size/modtime/hash each
individually enabled by `--compare`. Note the distinction rclone draws that a
naive differ does not: `deltaNewer` vs `deltaOlder` — an *older* modtime is a
signal, not just a change. Useful for us: a version going backwards is a
restore-from-backup, and probably shouldn't mint a new content version blindly.

### A5 — Deletions and mass-deletion guards

This is the section to copy from. rclone has **five** independent guards, at
increasing levels of paranoia.

**1. Errors suppress deletion entirely.** `deleteFiles`
(`fs/sync/sync.go:623-640`):

```go
if accounting.Stats(s.ctx).Errored() && !s.ci.IgnoreErrors {
    fs.Errorf(s.fdst, "%v", fs.ErrorNotDeleting)
    …
    return fs.ErrorNotDeleting
}
```

`fs.ErrorNotDeleting = errors.New("not deleting files as there were IO errors")`
(`fs/fs.go:44`), with the sibling `ErrorNotDeletingDirs`. Checked again before
the delete-after pass and before empty-dir pruning (`sync.go:991-1010`), and in
`deleteEmptyDirectories` (`sync.go:672-677`). **Any** listing error anywhere in
the run disarms deletion for the whole run. This is precisely the guard our
`architecture.md` needs and does not yet state: a partial listing must never
produce tombstones.

**2. `--delete-after` is the default and is documented as the safest mode**
(`docs/content/docs.md:2841-2849`): deletions are collected during the copy
pass and executed only after it completes without error.

**3. `--max-delete` / `--max-delete-size`** — hard counters, enforced in
`fs/accounting/stats.go:654-674`, and notably wrapped in `fserrors.FatalError`
so the run does **not** retry:

```go
errMaxDelete     = fserrors.FatalError(errors.New("--max-delete threshold reached"))
if ci.MaxDelete >= 0 && s.deletes+1 > ci.MaxDelete { return errMaxDelete }
```

**4. bisync: proportional delete abort.** `excessDeletes`
(`cmd/bisync/deltas.go:544-561`) — `--max-delete` here is a *percentage*
(default 50) of the prior listing count, not an absolute:

```go
curRatio = float64(ds.deleted) / float64(ds.oldCount)
if curRatio <= maxRatio { return false }
fs.Errorf("Safety abort", "too many deletes (>%d%%, %d of %d) on %s %s. Run with --force if desired.", …)
```

Checked for both sides before any change is applied (`operations.go:347-353`).

**5. bisync: three more heuristics that are each a small stroke of genius.**

- **"all files changed" abort** (`operations.go:356-368`). `deltaSet.foundSame`
  is set the moment one file is seen unchanged (`deltas.go:250-254`). If *no*
  file matched, bisync aborts with "all files were changed". The comment names
  the real-world cause: a DST/timezone shift making every modtime differ. Our
  analogue: a provider changing its ETag algorithm, or a connector bug, would
  otherwise trigger a full re-extraction of the corpus. **A "nothing matched ⇒
  refuse to act" tripwire is cheap and would have saved us a five-figure GPU
  bill.**
- **Empty-listing abort** (`checkListing`, `cmd/bisync/listing.go:402-410`):
  "Empty %s listing. Cannot sync to an empty directory" → `critical` +
  `retryable`. An unmounted volume or an auth failure that returns 200-with-zero-
  entries cannot wipe the other side.
- **`--check-access`** (`operations.go:495-529`): the user places sentinel files
  named `RCLONE_TEST` (`cmd/bisync/cmd.go:69`) in the tree. Before applying
  changes, bisync asserts the *same set* of sentinels is visible on both paths.
  If counts differ or a name is missing, abort. This detects "the mount is up but
  a subtree is silently missing" — the failure a per-path diff cannot see. It is
  a canary in the corpus. For a federation product where a SharePoint sync-scope
  can silently narrow, this is directly applicable.

Also relevant: on a prior critical abort, the listings are renamed to `.lst-err`
to **lock out further runs** until an explicit `--resync` (`operations.go:297`).
Fail-closed, not fail-open.

### C1 — The `fs.Fs` / `fs.Object` abstraction and `Features()`

The core interfaces (`fs/fs.go`, `fs/types.go`) are small: `Fs` is `Name`,
`Root`, `String`, `Precision`, `Hashes`, `Features`, `List`, `NewObject`, `Put`,
`Mkdir`, `Rmdir`. `Object` is `Fs`, `Remote`, `ModTime`, `Size`, `Storable`,
`SetModTime`, `Open`, `Update`, `Remove`, plus `Hash`.

Everything beyond that minimum is an **optional interface**, discovered by type
assertion and cached as a function pointer in a `Features` struct. `Features`
(`fs/features.go:14`) has ~42 booleans and ~30 function-pointer fields.
`Features.Fill(ctx, f)` (`fs/features.go:289+`) does the assertions once:

```go
if do, ok := f.(Purger);  ok { ft.Purge = do.Purge }
if do, ok := f.(Copier);  ok { ft.Copy  = do.Copy  }
```

Three design moves worth naming:

- **Capability = presence of a function pointer, not a boolean.** Callers write
  `if do := f.Features().DirMove; do != nil { … }`. There is no way to claim a
  capability you didn't implement, and no separate declaration to drift out of
  sync with the implementation. Our `Capabilities` is a declaration *separate*
  from the method, which can lie.
- **`Features.Disable(name)` / `DisableList`** (`fs/features.go:217-260`) —
  reflection-driven, so any capability can be turned off at runtime
  (`--disable ServerSideMove`). Operationally invaluable: when a backend's
  server-side copy is broken this week, you switch it off without a release.
  We have nothing equivalent and should.
- **`Features.Enabled()`** returns `map[string]bool` for introspection — this is
  what our read-only inspector wants for the sources page, and rclone gets it
  for free from reflection.

**Honest comparison with our three (really four) axes.** Ours, from
`architecture.md` §4.1: `stable_object_id`, `change_feed`,
`hash_without_download`, `permissions`, collapsed to a `tier`.

rclone has no `stable_object_id` axis (it has per-object `IDer` instead), and no
`permissions` axis. We have those and rclone doesn't, correctly — they are
identity and access concerns rclone is not in the business of.

What we are missing, taken directly from `fs/features.go` and each with a real
consequence for us:

| rclone feature | Why we need the axis |
|---|---|
| `CaseInsensitive` | SharePoint/OneDrive/local-mac are case-insensitive. `a.pdf` → `A.pdf` is a *rename* on Dropbox and a *no-op* on SharePoint. Our path-based pairing will produce spurious events without this. bisync needs a whole `AliasMap` (`deltas.go:264+`) for it. |
| `DuplicateFiles` | Google Drive permits two objects with the same path in the same folder. Our `document_locations` "one current location" invariant assumes path uniqueness. This axis says when that assumption is false. |
| `SlowModTime` / `SlowHash` | We have one boolean, `hash_without_download`. rclone splits *availability* from *cost*, per-attribute, and lets the fingerprint composition depend on it (`fs/fingerprint.go:36,44`). Our `hasher` callback is the right shape but the connector cannot currently say "you may have this, but it costs a round trip." |
| `PartialUploads` | "uploaded file can appear incomplete on the fs while it's being uploaded." We will hash a half-written file, mint a content version, run extraction, and then do it again. This is a *guaranteed* production bug for local/SFTP sources and we have no axis for it. Strongest single omission. |
| `BucketBased` / `CanHaveEmptyDirectories` | S3 has no real directories. Our `SourceFolder` identity model presumes folders exist as objects that can be renamed. On S3 a "folder rename" is n copies + n deletes with no folder entity at all. |
| `ReadMetadata` / `UserMetadata` | Whether provider-side custom metadata is available — the natural place to *stamp our own document_id onto the object* (see F3). |
| `ServerSideAcrossConfigs` | Whether two configured remotes of the same type can move between themselves — the multi-tenant/multi-drive case. |
| `Precision()` (a method, not a flag) | Modtime granularity per backend, e.g. 1s on FAT/SFTP, 1ns on local. Our modtime comparisons have no notion of a modify window. |

Also structural, not a flag: rclone's `Fs.Hashes() hash.Set` returns the *set*
of supported hash types, and `sync` computes `commonHash` as the intersection of
source and destination (`sync.go:246`). We assume one hash algorithm globally.
The moment we pair content across two providers (Dropbox = its own SHA-256
block scheme, S3 = MD5 ETag, Drive = MD5/SHA-256) we need the intersection
concept or cross-provider dedup silently never fires.

**Verdict on C1:** our axes are correctly *identity-focused*, which rclone's are
not. But rclone's are correctly *cost- and semantics-focused*, which ours are
not. We should add `case_insensitive`, `partial_uploads`, `duplicate_paths`,
`modtime_precision`, `hash_types` (a set), and split each cheap/expensive axis
into available vs. cheap. And we should consider replacing the declaration-based
capability with presence-of-method plus a runtime `disable` list.

### C2 — `ChangeNotify`

It exists (`fs/features.go:91-94`):

```go
ChangeNotify func(context.Context, func(string, EntryType), <-chan time.Duration)
```

Implemented by **15 of 70 backends** (`grep -rl 'func (f \*Fs) ChangeNotify' backend/`):
`box`, `drive`, `dropbox`, `onedrive`, `pcloud`, `pixeldrain`, `huaweidrive`,
plus the wrapping backends `archive`, `cache`, `chunker`, `combine`, `compress`,
`crypt`, `hasher`, `union`. So **7 real providers**. Notably absent: **local**
(no inotify/FSEvents), s3, sftp, webdav, azureblob, gcs.

Now the two facts that decide the question. The callback signature is
`func(path string, entryType EntryType)` — **a path and a file/dir flag. No id,
no old path, no event kind, not even created-vs-deleted.** And the cursor is not
durable: `backend/dropbox/dropbox.go:1610-1652` acquires it at goroutine start —

```go
// get the StartCursor early so all changes from now on get processed
startCursor, err := f.changeNotifyCursor(ctx)
```

— and holds it only in memory. It is a **cache-invalidation bus for the VFS**
(`vfs/`, `cmd/mount`), not a durable change feed. Restart the process and
everything between shutdown and startup is invisible, with no way to detect
that it was missed.

We consume Dropbox's `list_folder/continue` delta and Graph's delta feed and
**persist the cursor in the same transaction as the batch** (`architecture.md`
§4.6) precisely so a restart replays rather than skips. rclone deliberately
does not. Using rclone's `ChangeNotify` as our change feed would be a downgrade
from delta-cursor semantics to "poll and hope".

**Could rclone be the connector layer?** See F1 — the short answer is: as a
*byte-fetching and enumeration* layer, yes and it would be a large win; as a
*change-detection and identity* layer, no, and its two lossy interfaces
(`ChangeNotify` path-only, `lsjson` per-object) are why.

One genuinely attractive option that deserves naming: **`rclone rcd` + `lsjson`
with `--files-only --hash --format ...` including the `ID` field**
(`fs/operations/lsjson.go:206`), consumed over the rc HTTP API
(`operations/list`). That gives us, for ~70 providers with zero connector code:
path, size, modtime, hash where cheap, **and the provider's stable id where the
backend implements `IDer`**. Our identity engine could run on top of that as a
tier-2/tier-3 snapshot source, using rclone purely as a uniform lister and byte
reader while we keep all state. That is the version of "use rclone" that
survives scrutiny — and it explicitly gives up delta feeds.

---

## 2. Syncthing

The headline: **Syncthing is a fully stateful, multi-master engine whose
identity is still the path.** It has everything we envy — a durable per-folder
database, a monotonic sequence cursor, block-level content addressing,
version vectors for conflict detection — and it *deliberately* has no file id
and no rename in its wire protocol. Rename becomes a local optimisation,
never a fact.

### A1 — What is "the same file"?

`protocol.FileInfo` (`lib/protocol/bep_fileinfo.go:115-152`) is the unit of the
Block Exchange Protocol. Its fields:

```go
Name               string      // the folder-relative path — the identity
Size, ModifiedS, ModifiedNs, ModifiedBy
Version            Vector      // version vector: {deviceShortID -> counter}
Sequence           int64       // per-device monotonic cursor
Blocks             []BlockInfo // (offset, size, sha256) per block
BlocksHash         []byte      // sha256 over the concatenated block hashes
PreviousBlocksHash []byte
Deleted            bool
Type               FileInfoType
```

**There is no id field.** `Name` is the primary key. This is visible right down
into storage — the SQLite schema (Syncthing 2.x; the LevelDB store is now
`internal/db/sqlite/olddb`), `internal/db/sqlite/sql/schema/folder/20-files.sql`:

```sql
CREATE TABLE IF NOT EXISTS files (
    device_idx INTEGER NOT NULL,
    sequence INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
    remote_sequence INTEGER,
    name_idx INTEGER NOT NULL,        -- FK to file_names(name) — the identity
    type, modified, size, version_idx, deleted, local_flags,
    blocklist_hash BLOB
) STRICT
```

`file_names(idx, name UNIQUE)` interns paths. Identity is a path, interned.

**But content identity is first-class.** `BlocksHash` is
`sha256(concat(block.Hash for block in blocks))`
(`lib/protocol/bep_fileinfo.go:656-662`) — a Merkle-ish digest of the whole
content. `BlocksEqual` (`bep_fileinfo.go:571`) short-circuits on it. And blocks
are stored in a genuinely content-addressed table
(`sql/schema/folder/50-blocks.sql`):

```sql
CREATE TABLE blocklists (blocklist_hash BLOB PRIMARY KEY, blprotobuf BLOB) STRICT, WITHOUT ROWID;
CREATE TABLE blocks (hash BLOB, blocklist_hash BLOB, idx INTEGER, offset INTEGER, size INTEGER,
                     PRIMARY KEY(hash, blocklist_hash, idx)) STRICT, WITHOUT ROWID;
```

The comment states the intent plainly: block lists are stored separately
"to reduce database size by reusing the same block list entry for all devices
announcing the same file." That is exactly the argument for our
`content_objects` table — one row per distinct content, many pointers to it.

Note also `blocks` is queried by hash — `AllLocalBlocksWithHash(folder, hash)`
(`internal/db/interface.go:74`) — used by `copyBlock`
(`lib/model/folder_sendrecv.go:1444`) to satisfy a needed block from *any* local
file in *any* folder that has `BlockIndexing` enabled
(`folder_sendrecv.go:1331-1337`). Cross-folder content reuse, keyed on hash.
Direct analogue: our `DerivedArtifact → content_objects` FK gives cross-provider
reuse for the same reason.

### A2 — Rename/move detection: the "rename shortcut"

This is the most instructive finding in the whole review.

**In the protocol, a rename does not exist.** The scanner sees the old path gone
and marks it deleted (`lib/model/folder.go:840-841`, `nf.SetDeleted(f.shortID)`),
and sees the new path as new. Both go into the index with new sequence numbers
and are announced to peers as *two independent FileInfo updates*.

The receiving side then reconstructs the rename **as a local disk optimisation**
(`lib/model/folder_sendrecv.go`):

1. While walking the "need" list, every incoming *deletion* whose local file
   still exists is recorded twice — into `fileDeletions[name]` and into a
   bucket keyed by content (`folder_sendrecv.go:379-381`):

   ```go
   fileDeletions[file.Name] = file
   // Put files into buckets per first hash
   key := string(df.BlocksHash)
   buckets[key] = append(buckets[key], df)
   ```

2. Later, for every file that needs *pulling*, before checking availability from
   peers (`folder_sendrecv.go:470-489`):

   ```go
   // Check our list of files to be removed for a match, in which case
   // we can just do a rename instead.
   key := string(fi.BlocksHash)
   for candidate, ok := popCandidate(buckets, key); ok; … {
       desired := fileDeletions[candidate.Name]
       if err := f.renameFile(candidate, desired, fi, dbUpdateChan, scanChan); err != nil { continue }
       delete(fileDeletions, candidate.Name)
       continue nextFile
   }
   ```

3. `renameFile` (`folder_sendrecv.go:958-1090`) performs an `os.Rename`, then
   writes **both** database updates — the source marked deleted and the target
   created — and accounts the saved bytes under `blockStats["renamed"]`
   (line 1077). Comment at 1080: "The file was renamed, so we have handled both
   the necessary delete and the new file."

So: the pairing key is `BlocksHash` — the full-content digest, exactly rclone's
`--track-renames-strategy hash` but with the digest already precomputed and
stored, so it is free. `popCandidate` (`folder_sendrecv.go:517-524`) takes the
first candidate; ambiguity among identical-content files is again resolved
arbitrarily.

**Failure modes:**

- **Rename + edit ⇒ no match.** Same universal hole as rclone. `BlocksHash`
  differs, the shortcut misses, and the file is pulled over the network.
  Partially mitigated by block-level reuse: the *pull* will find most blocks
  locally via the `blocks` table, so the network cost collapses even when the
  rename is missed. **This is the cleverest thing here: the graceful degradation
  path is content-addressed rather than binary.** A missed rename costs a little,
  not everything.
- **The rename is never durable knowledge.** Nothing in the database or the
  event stream records "A became B". Only `blockStats["renamed"]` is
  incremented — a *counter*. A third device that was offline sees only
  delete + create and, if it never had the content, pulls it fresh.
- **Ordering dependence.** The shortcut only fires if the deletion is processed
  into a bucket before the creation is popped from the queue. Deletions are
  gathered in the same `handleFile`-dispatch loop that queues creations
  (`folder_sendrecv.go:355-395` then `436+`), so within a single pull iteration
  it works; across iterations, a rename split over two pulls degrades.
- **Symlinks and directories are excluded** from the bucketing
  (`folder_sendrecv.go:365-372, 377`) — only regular files get the shortcut.

**Lesson for us, stated bluntly:** Syncthing has a stateful database and still
chose to make rename an *inference at consumption time* rather than a fact in
the model. That is the right choice for a byte-mover, because a wrong inference
costs one redundant transfer. It is the wrong choice for us, because a wrong
inference costs a document's entire derived history and a right one saves an
LLM run. Our decision to emit `Renamed`/`Moved` as first-class durable events is
justified precisely by the asymmetry of the error cost — and that is the
sentence to put in our design docs.

### A3 — Folder rename with descendants

No special handling. A directory rename with n descendants produces `2n+2`
FileInfo updates in the index (n deletes, n creates, plus the two directory
entries), all propagated over the wire. Each descendant is then rename-shortcut
individually on each receiving device — so the *disk* cost is n renames and the
*network* cost is near zero, but the index churn is fully O(n) and the sequence
number advances 2n+2 times.

Directory deletions are deliberately deferred to the end of the pull
(`folder_sendrecv.go:366-368`: "Perform directory deletions at the end, as we
may have files to delete inside them"), and `checkParent`
(`folder_sendrecv.go:466`) ensures a file's parent exists before pulling it.
Both are ordering constraints we need in our subtree expansion too.

### A4 — Persisted state

Per-folder SQLite database (`internal/db/sqlite/`), tables:
`files`, `file_names`, `file_versions`, `fileinfos` (the raw protobuf blob,
split out "to keep the files rows smaller"), `blocklists`, `blocks`, `mtimes`,
`indexids`, `counts`, `devices`, plus a generic `kv`.

Three details worth stealing:

- **`sequence INTEGER PRIMARY KEY AUTOINCREMENT` is the cursor.** Every
  insert/update gets a new global sequence. Index exchange is then "send me
  everything above sequence N" (`lib/model/indexhandler.go:60-98, 258-295`,
  `localPrevSequence` / `sentPrevSequence`). It falls back to a full index
  (`startSequence = 0`) when the peer's `IndexID` doesn't match — i.e. **the
  cursor is validated against an epoch token, and a mismatch triggers a full
  resync rather than silent divergence.** Our `list_changes(cursor)` should carry
  the same epoch discipline: a cursor from a different database generation must
  be rejected, not trusted.
- **The `mtimes` table** (`50-mtimes.sql`) maps `name → (ondisk, virtual)`.
  This is a shim for filesystems with coarse or lying mtimes (FAT, some Android,
  network mounts): Syncthing remembers what the mtime *should* be and what the
  filesystem actually reports, so a lossy filesystem doesn't cause spurious
  rescans. We will need this for SFTP/WebDAV/S3 the moment we compare modtimes.
- **Blocklists are GC'd manually, not by trigger** — comment in
  `50-blocks.sql`: "not using a trigger as that was too performance impacting."
  Relevant to our `content_objects` reference counting: do not put it in a
  trigger.

Version vectors (`Vector`, `lib/protocol/vector.go`) give causal ordering and
conflict *detection* across devices. We are single-master over each source, so
we do not need them — but the concept we do need is `PreviousBlocksHash`
(`bep_fileinfo.go:200-207`), which lets a receiver verify it is applying a
delta to the version it thinks it has. That is a cheap guard against applying a
content change to the wrong base version.

### A5 — Deletions and mass-deletion guards

Deletion detection is set-difference against the database, but with a notable
detail (`lib/model/folder.go:822-841`):

```go
// The file is not ignored, deleted or unsupported. Lets check if
// it's still here. Simply stat:ing it won't do as there are
// tons of corner cases (e.g. parent dir->symlink, missing permissions)
if !osutil.IsDeleted(f.mtimefs, fi.Name) { … continue }
nf := fi
nf.SetDeleted(f.shortID)
```

**A file is not deleted because it was absent from a listing. It is deleted
because a dedicated `IsDeleted` probe says so.** `osutil.IsDeleted` distinguishes
"not there" from "there but unreadable" and from "parent is now a symlink". That
distinction is the guard, and it is per-file rather than per-run — cheaper and
more precise than rclone's global "any error ⇒ don't delete".

The guards:

1. **Folder marker.** `checkFilesystemPath`
   (`lib/config/folderconfiguration.go:217-244`) requires both the folder root
   and a marker (`.stfolder`, `DefaultMarkerName`, line 37) to exist. Missing
   marker returns:

   ```go
   ErrMarkerMissing = errors.New("folder marker missing (this indicates potential
       data loss, search docs/forum to get information about how to proceed)")
   ```

   This is checked in `getHealthErrorWithoutIgnores` (`lib/model/folder.go:379`)
   before scanning or pulling — so an unmounted volume, or a root path that
   exists but is the wrong directory, halts the folder instead of announcing
   every file as deleted. **This is the single most copyable safety mechanism in
   this document**: a sentinel object inside the synced tree that proves you are
   looking at the tree you think you are. rclone's `--check-access` is the same
   idea, opt-in; Syncthing's is mandatory and on by default. Note it is a superset
   of an empty-listing check: it also catches "listing returned the *wrong*
   tree", which an empty check cannot.
2. **Disk-space health check** on the database volume (`folder.go:383-390`) —
   refuse to operate rather than operate with a database you cannot write.
3. **`Deleted` is a tombstone with a version vector, not a row deletion.** The
   FileInfo stays in the index with `deleted=1`. A delete can therefore be
   *outvoted* by a peer's newer version, and a resurrection is representable.
   Same shape as our tombstones — and it is what makes "restore from tombstone"
   (our phase 5) work.
4. **Receive-only folders and the versioner.** `receiveonly` folders keep local
   changes as a separate flagged state and require an explicit "revert"
   (`reconcileReceiveOnlyToGlobal`, `folder.go:833`); the versioner
   (`lib/versioner/`) moves deleted/overwritten files to `.stversions` instead
   of unlinking. Deletion is soft by default at the *filesystem* level too.
5. **Temp file lifetime** — `.syncthing.*.tmp` files older than `TempLifetime`
   are cleaned (`lib/scanner/walk.go:316`), and in-progress files are never
   announced. This is rclone's missing `PartialUploads` axis, handled by
   convention: **never index anything you can tell is mid-write.**

---

## 3. Perkeep (formerly Camlistore)

Perkeep, at commit `9406ea272705d1f8f63c9b2ed31274962c30e3e1` (2026-01-31), is the
only system in this review whose *design goal* is the same as ours: durable
identity for content whose location and metadata change. It is worth studying
carefully and then not adopting wholesale. Here is why.

### B1 — The model

**Blobs.** Everything is an immutable blob addressed by
`digestname-hexdigest`. Current default is SHA-224 (`sha224Digest`,
`pkg/blob/ref.go:510-545`; historical blobs are `sha1-`, still parsed at
`ref.go:454-490`). `blob.RefFromBytes` / `RefFromHash`
(`pkg/blob/ref.go:428-452`) is the whole addressing scheme. The storage
interface is deliberately minimal — from `doc/overview.md:125-133`:

> "The only metadata a storage server needs to track per-blob is its size.
> (No other metadata is permitted, as it's stored elsewhere)"

**Schema blobs.** JSON blobs with a `camliType`. `file`
(`doc/schema/file.md`) carries the common metadata (`fileName`,
`unixPermission`, `unixMtime`, … `doc/schema/common.md`) plus a `bytes`
description (`doc/schema/bytes.md`) — a recursive hash tree of
`{blobRef|bytesRef, size, offset}` parts. So content is a Merkle tree and large
files are chunked, deduplicated, and range-addressable. Absence of a `blobRef`
in a part encodes a sparse hole — a nice touch.

**Permanodes.** `doc/schema/permanode.md`, and this is the whole idea:

> "A permanode is an anchor from which you build mutable objects. To serve as a
> reliable (consistently nameable) object, it must have no mutable state
> itself. In fact, a permanode is really just a signed random number."

```json
{"camliVersion": 1, "camliType": "permanode",
 "random": "615e05c68c8411df81a2001b639d041f",
 <REQUIRED-JSON-SIGNATURE>}
```

Constructed by `schema.NewUnsignedPermanode` and signed
(`pkg/client/client.go:1449-1452`). Because it contains nothing but entropy and
a signature, its blobref is a stable, meaningless name. **That is exactly what
our `document_id` UUID is** — Perkeep's permanode is a UUID that happens to be
self-certifying and content-addressed.

**Claims.** Mutable state is a stream of signed claims that *reference* a
permanode (`doc/schema/permanode.md`):

```json
{"camliType": "claim", "camliSigner": "…",
 "claimDate": "2010-07-10T17:20:03.9212Z",
 "permaNode": "sha1-xxxxxxx",
 "claimType": "set-attribute", "attribute": "camliContent", "value": "sha1-yyyyyyy",
 "camliSig": "…"}
```

`claimType` ∈ `set-attribute | add-attribute | del-attribute | delete | multi`
(`multi` documented as not implemented, issue 110). The state of a permanode is
computed by **replaying claims in `claimDate` order**. The replay is literally
this loop, `pkg/index/corpus.go:1320-1373`:

```go
for _, cl := range pm.Claims {                     // sorted by ClaimPtrsByDate (corpus.go:193)
    if cl.Attr != attr || cl.Date.After(at) { continue }
    switch cl.Type {
    case DelAttributeClaim: … remove
    case SetAttributeClaim: dst = append(dst[:0], cl.Value)
    case AddAttributeClaim: dst = append(dst, cl.Value)
    }
}
```

Note the `at time.Time` parameter. **Every query is as-of a point in time for
free**, because state is a fold over a timestamped log. `doc/overview.md:99-101`:
"you can look at an object as it existed at any point in time, just by ignoring
mutations after a certain point."

Key attributes: `camliContent` (permanode → content blobref — *the* indirection),
`camliMember` (set membership), `camliPath:<name>` (dynamic directory entries),
`camliRoot`, plus `title`, `tag`, `description`.

**The index is a pure derived cache.** `doc/overview.md:146-150`:

> "you can lose your index at any time. If your database holding your index
> goes corrupt, just delete it all and re-replicate from your storage to your
> index: it'll be re-indexed and search will work again."

The index is even *implemented as a blobserver* — "Putting a blob indexes it,
enumerating returns what has been indexed, and getting isn't supported"
(`overview.md:135-145`, `pkg/index/index.go`, `blobserver.RegisterStorageConstructor("index", …)`).
Backends: memory, SQLite, LevelDB, MySQL, Postgres, MongoDB. **Blobs are truth;
everything queryable is a rebuildable projection.** That is a property our
registry does not have and arguably should: today our `documents`/`locations`
tables *are* the truth, so a schema bug is unrecoverable.

### A2/A3 — Rename and move in Perkeep: the best answer in this document

Because the hierarchy is `camliPath:<name> → permanode-ref` rather than a path
string, **a rename is a relink, and identity is untouched by construction.**
The FUSE write layer shows it exactly (`pkg/fs/mut.go:453-520`):

```go
// Add a camliPath:name attribute to the dest permanode before unlinking it from
// the source.
claim := schema.NewSetAttributeClaim(n2.permanode, "camliPath:"+req.NewName, target.permanodeString())
…
delClaim := schema.NewDelAttributeClaim(n.permanode, "camliPath:"+req.OldName, "")
…
// If target is a directory then update its title.
claim := schema.NewSetAttributeClaim(dir.permanode, "title", req.NewName)
```

Three claims. The moved object's permanode is not modified at all. Its tags,
title, content history, and every derived fact keyed to it survive trivially.

**And a folder rename is O(1) regardless of descendant count** — the descendants
are referenced by permanode ref, not by path, so nothing about them changes.
This is the one system here where A3 has a genuinely satisfying answer, and the
reason is purely representational: *it never stored a path in the first place*.

Compare our design: `document_locations` stores paths, so folder rename requires
phase-0 subtree expansion and O(n) location rows. The Perkeep lesson is not
"adopt permanodes" — it is: **store parentage as a folder-id reference, not as a
denormalised path string, and materialise paths on read.** Our `SourceFolder`
table already gives us folder identity; if `document_locations` held
`(folder_id, name)` instead of a full path, a folder rename would be one row
update and our phase-0 expansion would exist only to *emit events*, not to
rewrite state. That is a concrete, cheap, high-value change.

### The uncomfortable part: how does Perkeep re-identify a file it saw before?

This is where the story breaks, and it is the finding that decides F2.

`pk-put file` with no flags creates `file`/`bytes` blobs and **no permanode at
all** — no identity object, nothing to attach metadata to
(`doc/files-and-permanodes.md`: "when one uses e.g. `pk-put file somefile`, one
does not see any representation of the uploaded file in the Web UI").

`--filenodes` creates a **planned permanode**, and the key is the content digest
(`cmd/pk-put/files.go:694-712`):

```go
// Use a fixed time value for signing; not using modtime
// so two identical files don't have different modtimes?
permaNodeSigTime := time.Unix(0, 0)
permaNode, err := up.UploadPlannedPermanode(ctx, sum, permaNodeSigTime)   // sum = whole-file blobref
…
contentAttr := schema.NewSetAttributeClaim(permaNode.BlobRef, "camliContent", fileRef.String())
```

`NewPlannedPermanode(key)` (`pkg/schema/schema.go:652-656`) replaces the random
field with a fixed `key`. Combined with a fixed signing time, the permanode's
blobref becomes a **deterministic function of the file's content**.

Read the consequence carefully:

- **Rename ⇒ same permanode.** Content unchanged ⇒ same planned key ⇒ same
  permanode, and the upload is deduped. Identity survives renames for free.
  Same content in two places ⇒ *one* permanode. Perfect dedup.
- **Edit ⇒ a brand new permanode.** Different content ⇒ different key ⇒
  different identity. Every tag, title, and annotation attached to the old
  permanode stays on the old one, describing the old bytes.

So content-based permanodes give durable identity across renames but **not
across edits** — the exact inverse of what a document-intelligence platform
needs. Editing a contract must not mint a new document; it must add a version.

The alternative, `--permanode` / `UploadNewPermanode` (random), gives identity
that survives edits (just `set-attribute camliContent` to the new blobref) but
**mints a fresh permanode on every invocation** — there is no automatic
re-identification of "the file I saw last crawl". Perkeep's crawl-side change
detection is a local **stat cache** keyed on `(pwd, filename, os.FileInfo)`
(`cmd/pk-put/cache.go:36-53`, `CachedPutResult(pwd, filename, fi, withPermanode)`)
— i.e. path + size + mtime, the same heuristic as everyone else, and it is a
*performance* cache in `~/.cache`, not identity. A rename busts it and the file
is fully re-read and re-hashed.

**Perkeep therefore does not solve our problem.** It solves *representation* of
durable identity beautifully and leaves *assignment* of durable identity to the
user (you create a permanode and manually attach things) or to content hashing
(which breaks on edit). The identity engine — deciding "this new observation is
the thing I already know" — is the part Perkeep does not have. Which is a
strong, independent confirmation of our thesis: **the hard problem is resolution,
not representation.**

### A5 / deletion

Deletion is a signed `delete` claim naming a `target` (permanode or claim),
`doc/schema/delete.md`. Notably:

> "(Un)Deletions are not considered as modifications, so the claimDate of a
> delete claim is never considered as a modtime in the context of time
> constrained searches."

A delete is a tombstone claim; it is reversible by a later claim; and it is
excluded from "when did this change" reasoning. That last detail is a small
gem — we should make sure a tombstone does not bump a document's `modified_at`
and drag deleted things to the top of "recently changed".

Blob GC uses reachability from roots: permanodes and `keep` blobs
(`doc/schema/keep.md`: "A signed 'keep' edge for GC/indexing purposes. Expresses
a user's intent to keep an object"). There is no mass-deletion-on-failed-listing
concern because **nothing is ever deleted as a consequence of a scan.** Perkeep
is append-only by construction: a failed or partial crawl adds fewer blobs; it
can never subtract. That is the strongest possible version of our P5, and it is
free — it comes from immutability, not from a guard.

### B2 — Permanodes+claims vs. a relational registry with a UUID

Honest ledger.

**What the claim model gets right that our registry gets wrong:**

1. **Time travel is free.** Every attribute read takes an `at` parameter
   (`corpus.go:1320-1324`). We have `document_events` but our `documents` and
   `document_locations` rows are current-state; "what did the catalogue think in
   March?" requires replaying our event log, which we have not committed to
   being complete or replayable. Perkeep's is, by construction.
2. **Truth vs. cache is explicit.** Blobs are truth; the index is disposable and
   rebuildable. Our registry conflates them, so a bug in identity resolution
   writes unrecoverable state.
3. **Provenance and multi-writer.** Every claim is signed and attributed to a
   signer, and `AppendPermanodeAttrValues` can filter by signer
   (`corpus.go:1332-1338, 1349`). "Who asserted this summary, with which model
   version, and do I still trust them?" is answerable. For AI-derived
   assertions this is more than cosmetic — it is how you retract a bad model's
   output without losing the good.
4. **Merge without coordination.** Claims are commutative-ish (idempotent
   appends ordered by date), so two replicas can sync by exchanging blobs. Our
   registry needs a single writer.
5. **Parentage-as-reference makes folder rename O(1)** (above).

**What it gets wrong that a relational registry gets right:**

1. **Every read is a fold.** Perkeep needs `pkg/index/corpus.go` — a full
   in-memory materialisation of every permanode and claim — to make queries
   tolerable. That is the entire relational registry, rebuilt in RAM, plus the
   blob store. Our registry is the materialised view *as the primary artifact*,
   which is one system instead of two.
2. **Unbounded growth.** A claim per attribute change, forever, GPG-signed. A
   document whose summary is recomputed on every model upgrade accumulates
   claims linearly and they can never be compacted without breaking the "index
   is derivable" property.
3. **No relational integrity, no joins, no SQL.** Our
   `derived_artifacts → content_objects` FK is checkable by the database.
   In a claim world it is a convention. "Which documents have an embedding but
   no summary, in this source, over 1MB" is a SQL one-liner for us and a
   corpus-scan for Perkeep.
4. **Signing is a real cost and a real dependency.** Every mutation is a GPG
   signature (`doc/json-signing/`). For machine-generated enrichment at volume
   that is pure overhead we cannot amortise.
5. **It still doesn't answer the resolution question** (above). Adopting it
   buys representation and leaves the actual hard part untouched.

---

## 4. git-annex

**Caveat on method:** the upstream Haskell repo (`git.joeyh.name`) refused a
shallow clone ("dumb http transport does not support shallow capabilities") and
a filtered clone exceeded my time budget, so **this section is from the official
documentation, not from source.** Doc pages cited by URL. Treat the mechanism
descriptions as authoritative (they are maintainer-written and detailed) and the
absence of caveats as unverified.

### B1 — The model: content-addressed keys in a git tree

The unit of identity is a **key**. Format
(<https://git-annex.branchable.com/backends/>):

```
SHA256E-s744506832--08d2daced60b5eb6509044d5eefca82e7a6899350f49adc0083014229739515e.zip
│       │           │                                                              │
backend size(bytes)  content digest                                        original extension
```

Backends: the SHA-2/SHA-3/BLAKE2/BLAKE3/SKEIN families (each with an `E`
variant), `MD5`/`MD5E`, `SHA1`/`SHA1E`, `XXH3`, plus the non-content ones
`WORM`, `URL`, `VURL`, and the internal `GIT`/`GITBUNDLE`/`GITMANIFEST`. Default
is `SHA256E`.

The `E` suffix appends the original file extension, because "many programs
examine symlink target extensions; lacking them causes confusion in calibre and
macOS applications." **The documented cost is exactly the one we care about:
extensions "may prevent identical-content recognition"** — the same bytes as
`.jpg` and as `.jpeg` are two different keys, hence two copies and two lots of
derived work. Lesson: *do not mix presentation metadata into a content
identifier.* Our `content_objects` key must be the digest alone; mime type and
extension belong on the document/version, not the content. If we ever key an
artifact on `(hash, mime)` we have reinvented `SHA256E`'s bug.

`WORM` is the anti-pattern, and it is instructive because it is exactly the
heuristic our tier-3 connectors are forced into: key = **filename + size +
mtime**, "assumes that any file with the same filename, size, and modification
time has the same content." Documented failure modes: collisions on identical
metadata with different content; no corruption detection; and it is "prohibited
from many special remotes for security reasons." Note the second-order effect
that matters for us: a WORM key changes when the *filename* changes, so under
WORM **a rename destroys identity** — the mechanism in A2 below stops working.
Directly analogous: on a provider with no id and no hash, our identity is as
weak as WORM, and we should say so in the inspector rather than implying
"tier 3" is merely slower.

### A2 — Rename detection: the trick is that there is nothing to detect

An annexed file in the working tree is a **symlink** whose target is the object
path under `.git/annex/objects/`, or in unlocked (v7+/v8) mode a **pointer
file** whose content is (<https://git-annex.branchable.com/internals/pointer_file/>):

```
/annex/objects/SHA256E-s1234--<digest>.pdf
```

Either way, **what git stores at the path is a blob containing the key**. Git's
tree entry maps `path → blob`. Renaming the file changes the tree entry and
leaves the blob — and therefore the key, and therefore the identity of the
content — bit-identical.

So git-annex does not *detect* renames. A rename is a change of a name in a
directory listing that provably cannot affect content identity, because the
name and the content identifier live in different objects. `git log --follow`
and `git diff -M` will report it as a rename via git's own similarity
detection, but git-annex does not need that: nothing in `.git/annex/objects/`
or in the git-annex branch mentions the path at all. Location tracking is keyed
on the *key*, never on the path.

**A folder rename with n descendants therefore costs zero identity work** — it
is one tree object rewrite in git, and the annex layer is untouched. Same
property as Perkeep, arrived at differently: separate the name from the
identifier and put them in different objects.

**Failure modes:**
- Under `WORM` (or `URL`), the key embeds the filename, so a rename *does*
  change the key and identity is lost. The property holds only for
  content-hash backends.
- `E`-variant keys embed the extension, so `mv a.jpeg a.jpg` changes the key.
  Renaming across extensions is not identity-preserving.
- Identity is content identity, not document identity. **Editing an annexed file
  produces a new key — a new identity — and the old key's location log and
  metadata do not follow.** git-annex's answer is git history: the *path* has a
  history of keys. So git-annex splits the two notions across two systems — git
  tracks path→key over time, the annex branch tracks key→locations. Our
  `documents` / `document_versions` / `content_objects` triple is the same
  split, made explicit in one system. That is a genuine validation of our
  schema: `documents` ≈ the git path history, `content_objects` ≈ keys.

### A4 — Persisted state: the `git-annex` branch

An orphan branch, "used for internal tracking of information about git-annex
repositories and annexed objects"
(<https://git-annex.branchable.com/internals/>). Contents:

- **Per-key location logs** at `aaa/bbb/<key>.log`, lines of
  `timestamp presence uuid`, where presence is `1` (present) / `0` (absent) /
  `X` (dead):
  ```
  1287290776.765152s 1 e605dca6-446a-11e0-8b2a-002170d25c55
  1287290767.478634s 0 26339d22-446b-11e0-9101-002170d25c55
  ```
- `uuid.log` (repo uuid → description), `remote.log` (uuid + `var=value` pairs +
  timestamp), `trust.log` (`1` trusted / `0` untrusted / `?` semi-trusted /
  `X` dead), `config.log`.

The design rule is the one to steal, quoted verbatim:

> "The files in this branch are all designed to be auto-merged by simply
> concacenating them together. So each line has a timestamp, to allow the most
> recent information to be identified."

**Every fact is a timestamped line in an append-only file, and conflict
resolution is concatenate-then-take-latest-per-key** (union merge). This is
CRDT-by-convention with no coordinator, and it is why git-annex works with
sneakernet and offline repos. Note the convergence with Perkeep: both chose
"timestamped append-only assertions, folded on read" over "mutable current
state", and both got multi-writer merge as a consequence.

Object storage is `.git/annex/objects/aa/bb/<key>/<key>` — the key appears
twice, and the docs explain why: "This two-level structure is used because it
allows the write bit to be removed from the subdirectories as well as from the
files. That prevents accidentally deleting or changing the file contents."
Immutability enforced by filesystem permissions, not by hoping.

### A5 — Deletion safety: the strongest model here

`git annex drop` (<https://git-annex.branchable.com/git-annex-drop/>) —
"git-annex will refuse to drop content if it cannot verify it is safe to do so":

- **numcopies / mincopies** — before dropping, it consults the location log and
  confirms that at least N *other* repositories are recorded as holding the key.
- **trust levels** — an `untrusted` remote's claim to hold a copy does not count
  toward numcopies; a `dead` remote's is ignored entirely.
- **required content** — "Content that is required to be stored in the
  repository will not be dropped even if enough copies exist elsewhere."
- `--force` "bypasses safety checks … even from the last repository that is
  storing their content. Data loss can result."
- The docs steer users away: "Rather than dropping this file, try using:
  git annex move".
- Sharp edge worth noting: `--all`, `--branch`, `--unused`, `--failed`,
  `--key`, `--batch-keys` **automatically bypass numcopies and required-content
  checks**. Bulk mode silently disables the safety rail — the same shape as
  rclone's "silently disable `--track-renames`" and worth avoiding in our own
  bulk operations.

Garbage collection is opt-in and two-phase: `git annex unused` "checks the annex
for data that does not correspond to any files present in any tag or branch, or
in the git index" and only *reports*; `dropunused` acts, and "it won't lose data
unless you force it to" (<https://git-annex.branchable.com/git-annex-unused/>).

**Nothing about a failed listing can cause deletion**, for the same reason as
Perkeep: deletion is never a consequence of absence-from-a-scan. It requires an
explicit command, and even then a quorum check against recorded copies.

The transferable idea, and it is a good one: **make deletion require positive
evidence, and count evidence by trust.** Our tombstone decision today is
"absent from a listing ⇒ tombstone", which is an inference from absence. The
git-annex framing suggests a stronger rule for us: a tombstone requires either
(a) an explicit provider tombstone in a delta feed, or (b) absence from a
listing *that passed a health check*. Absence alone, from a listing we have not
validated, should produce a `Missing` state, not a tombstone — recoverable, and
distinguishable in the register.

---

## 5. Crawl-and-index: FSCrawler and Norconex

These two are our closest functional competitors — they crawl a source, extract
with Tika, and push to a search index. They are also the clearest demonstration
of why our thesis is a product and not a refinement.

Commits read: `dadoonet/fscrawler` @ `dbbf155044f2` (2026-08-21);
`Norconex/crawler` @ `2eac45b8` (2026-08-20, which is the **unreleased V4**
line — the V3 `CrawlDocRecord` / `DataStore` abstraction no longer exists at
this HEAD).

### D1 — Identity and change detection

**FSCrawler: the Elasticsearch `_id` is a hash of the full path.** Confirmed in
`core/src/main/java/fr/pilato/elasticsearch/crawler/fs/FsParser.java:1557-1568`:

```java
private String generateIdFromFilename(String filename, String filepath) … {
    String idSource = filepathForId.endsWith("/") ? filepathForId.concat(filenameForId)
                                                  : filepathForId.concat("/").concat(filenameForId);
    return fsSettings.getFs().isFilenameAsId() ? filename : sign(idSource);
}
```

`sign()` is `framework/…/framework/SignTool.java:55-80`, MD5 by default. Every
document also carries `path.root = sign(dirname)` (`FsParser.java:1295`), which
is what the deletion sweep queries on.

**Identity is location, hashed.** A rename or move changes `_id`, so it is a
delete plus an insert, with full Tika re-extraction at the new path. There is no
rename detection anywhere in the codebase.

A detail worth recording as a warning to ourselves: the default MD5 path uses a
deliberately *broken* hex encoding — `SignTool.toLegacyHex()` (line 73) does not
zero-pad (`0x0A` → `"a"`) and uses the **platform default charset** — frozen
forever for `_id` stability. The same path can hash differently on two machines
with different default charsets. **Pick a canonical byte encoding and padded hex
the first time; an identity function is permanently frozen the day it ships.**

Change detection is timestamps only (`FsParser.java:1200-1214`):

```java
if (Instant.EPOCH.equals(lastScanDate) || child.getLastModifiedDate().isAfter(lastScanDate)) return true;
if (child.getCreationDate() != null && child.getCreationDate().isAfter(lastScanDate)) return true;
if (shouldTrackAclChanges() && hasAclChanged(filename, filepath, child)) return true;
```

with `lastScanDate` deliberately skewed back 2 seconds when stored
(`FsParser.java:379`, citing issue #82) to cover filesystem timestamp
granularity — a hack we will need an equivalent of, and a reason to prefer
Syncthing's explicit `mtimes` table.

**FSCrawler computes a content checksum and never compares it.** `fs.checksum`
is consumed once, in `tika/…/TikaDocParser.java:171,259`
(`doc.getFile().setChecksum(...)`), stored as `file.checksum`, and read back
nowhere outside tests. The information needed for content-based identity is
collected and discarded — the same pattern as rclone's unused `IDer`.

**Norconex: identity is the reference string** — the URL, or for the filesystem
crawler the absolutised path (`crawler/fs/…/ledger/FsCrawlerEntry.java:48-58`).
It is the ledger key (`core/…/ledger/CrawlerEntryLedger.java:358-385`) and the
target-system id (`committer/core/…/CommitterUtil.java:74-95`). Since ES caps
`_id` at 512 bytes, `ElasticsearchCommitter.fixBadIds`
(`ElasticsearchCommitter.java:265,726-733`) truncates and appends a hash of the
truncated part, documented as "not 100%".

Norconex's change detection is genuinely better than FSCrawler's, via two
checksummers (`core/…/doc/pipelines/ChecksumStageUtil.java:46-104`): no previous
entry ⇒ `NEW`; equal checksum ⇒ `UNMODIFIED` and the stage rejects; else
`MODIFIED`.

- `MetadataChecksumStage` runs **before** `ImportModuleStage`
  (`crawler/fs/…/doc/pipelines/FsPipelines.java:63-90`) and is registered once
  per fetch directive, so on the METADATA directive it can reject a document
  **before the body is fetched or parsed**. Default for fs is
  `FsMetadataChecksummer` = `lastModified + "_" + fileSize`
  (`crawler/fs/…/checksum/FsMetadataChecksummer.java:60-68`).
- `DocumentChecksumStage` runs in the **committer** pipeline, after import.
  Default `Md5DocumentChecksummer` over extracted content
  (`…/checksum/impl/Md5DocumentChecksummer.java:71-106`). Being post-import, an
  `UNMODIFIED` verdict here saves the commit but **not** the parse.

That staging is the important structural idea: **a cheap check placed before the
expensive step, and an expensive check placed only before the step it can still
save.** Our pipeline has the same shape — metadata suggests a change, then the
`hasher` callback confirms it before processors run — and this is independent
confirmation we put the stages in the right order.

**Renames in Norconex: not detected.** Content hashes exist but are used only
for *within-session dedup* (`doc/pipelines/DedupService.java:31-32,66-99`,
off by default), and a hit marks the document `REJECTED` — it suppresses the
copy, it does not re-key identity. So a rename with dedup **on** is worse than
with it off: the new path is REJECTED as a duplicate while the old path becomes
an orphan, and since REJECTED is not a good state, `dealWithBadState` resolves
the fallback `DELETE`. The maintainers know — `ProcessFinalize.java:153-163`
carries a TODO: duplicate-marked references "should not be ever considered
orphans in the first place."

That is our thesis, admitted in a TODO by the most mature open-source crawler in
this space: **once you have content hashes, you have enough to detect a move,
and if you don't wire them into identity you actively make things worse.**

### D2 — Do they cache derived content?

**Neither. Both re-extract every time.**

FSCrawler runs `TikaDocParser` on every file that clears the timestamp check
(`FsParser.java:1424-1467`). The only derived state cached between runs is an
ACL hash map (`FsParser.java:1147-1197`, persisted by `FsAclsFileHandler`) —
notably, they built a derived-state cache and used it for *permissions* rather
than for extraction.

Norconex persists only `metaChecksum`, `contentChecksum`, timestamps,
`contentType`, `charset`, `depth`, and status flags
(`ledger/CrawlerEntry.java:47-75`). No extracted text, no parse output.

**This is the gap our product exists in.** Both compute a content hash; neither
uses it as a cache key for derived work; both therefore re-run extraction on a
mere touch of the mtime, and both throw away everything on a rename. Our
`derived_artifacts` keyed on `content_hash + processor + version + config` is
the thing neither has. When extraction is Docling plus OCR plus an LLM summary
rather than Tika, "re-extract on any timestamp change" stops being a performance
note and becomes the whole cost structure.

### A5 — Deletion safety: Norconex is the best in class, FSCrawler the worst

**FSCrawler**, per directory (`FsParser.java:1009-1057`):

```java
if (fsSettings.getFs().isRemoveDeleted()) {
    Collection<String> esFiles = getFileDirectory(filepath);   // ES term query on path.root
    for (String esfile : esFiles) {
        if (isIndexable(...) && !fsFiles.contains(esfile)) {
            esDelete(documentService, index, generateIdFromFilename(esfile, filepath));
```

What protects it:
- Root existence check before anything (`FsParser.java:370-372`,
  `FsCrawlerSourceNotFoundException`) — an unmounted **root** aborts the run.
  This is its only deliberate guard.
- Deletion is **per-directory**, computed only for directories actually listed
  this pass, so an aborted run cannot orphan-delete directories it never
  reached. Blast radius is a directory, not the index.
- ES-side failures fail safe: `getFileDirectory` catches
  `ElasticsearchClientException` and returns an **empty** list
  (`FsCrawlerManagementServiceElasticsearchImpl.java:119-122`), so nothing is
  deleted.

What does not, and this is the sharpest edge found in this entire review:
**a failed subdirectory listing deletes everything in that subdirectory.**
`plugins/fs-local-plugin/…/FsLocalPlugin.java:162-176` swallows a `Files.list()`
failure with `logger.warn("Error listing files in {}: {}", …)` and returns a
**partially filled or empty** result. `processDirectory` treats that as ground
truth. A permission change, a stale NFS handle, a transient EIO ⇒ silent mass
deletion of that directory's index entries, one WARN line. No count check, no
ratio threshold, no "the listing was empty but the index has 4 000 docs here"
tripwire. Related: dropping a `.fscrawlerignore` into an indexed folder
`break`s out of the child loop leaving `fsFiles` empty and then falls straight
into the deletion block (`FsParser.java:899-906`), purging the folder. And
`REQUEST_SIZE = 10000` with no pagination means directories over 10k files are
silently under-enumerated (safe direction — permanent orphans instead of
deletions — but the index drifts).

**Norconex** replaces per-run set difference with a *session*-scoped baseline,
and it is the design to copy. The ledger alternates between `ledger_a` and
`ledger_b` behind an alias (`CrawlerEntryLedger.java:61-141`); at the start of a
new run `archiveCurrentLedger()` (`:619-658`) makes last run's ledger the
**baseline**, and every reference reaching PROCESSED is *removed* from the
baseline (`updateEntry`, `:248-260`). What remains at session end is, by
definition, an orphan.

`orphansStrategy` (`core/…/CrawlerConfig.java:279-300`, enum `:70-86`) defaults
to **`PROCESS`**, not `DELETE`, and the javadoc says why:

> "Be careful: Setting the orphan strategy to `DELETE` is NOT recommended in
> most cases. There are times when a temporary failure such as a network outage
> or a web page timing out, may cause some documents not to be crawled. When
> this happens, unreachable documents would be considered "orphans" and be
> deleted while under normal circumstances, they should be kept. Re-processing
> them (default), is usually the safest approach to confirm they still exist
> before deleting or updating them."

Six layers sit between "the crawl went badly" and "we deleted the index":

1. **Orphan steps only run if the session reaches its end.** Orphan handling is
   appended *after* the main crawl step
   (`cmd/crawl/pipeline/DefaultCrawlPipelineFactory.java:41-87`), and
   `LocalPipelineManager.java:63-87` breaks the step loop on stop-requested and
   exits on any step exception. Documented in
   `docs/site/concepts/sessions.md:73-79`: "orphan deletion cannot be triggered
   by a run that stops early — the crawler exits before that stage."
2. **An interrupted run resumes the same session rather than re-baselining.**
   `session/CrawlerRunInfoResolver.java:139-176`: previous state
   `RUNNING`/`STOPPED`/`FAILED` ⇒ `RESUMED` with the same session id; only
   `COMPLETED` ⇒ a new `INCREMENTAL` session. `archiveCurrentLedger()` is called
   only on the non-resumed branch
   (`…/bootstrap/ledger/CrawlerEntryLedgerBootstrapper.java:180,233`). A failed
   run cannot manufacture a bogus baseline.
3. **Any reference touched at all is exonerated.**
   `cmd/crawl/pipeline/process/ProcessFinalize.java:100-104` marks PROCESSED and
   calls `updateEntry` for *every* outcome — including `ERROR`, `BAD_STATUS`,
   `UNMODIFIED`, `REJECTED`. Orphans are strictly references never reached.
4. **"Reached but broken" is handled separately from "never reached."**
   `ProcessFinalize.dealWithBadState` (`:130-202`) plus
   `…/spoil/impl/GenericSpoiledReferenceStrategizerConfig.java:36-53`. Defaults:
   `NOT_FOUND → DELETE`, `BAD_STATUS → GRACE_ONCE`, `ERROR → GRACE_ONCE`.
   **`GRACE_ONCE` deletes only if the document was also bad last run** — an
   explicit two-strikes rule for transient failures.
5. **`changeDiscovery: SOURCE_DELTA`** suppresses orphan requeueing entirely on
   incremental runs (`CrawlerConfig.java:91-104,305`;
   `DefaultCrawlPipelineFactory.java:58-68`) on the stated ground that in a
   delta-feed mode reference absence is not authoritative. **This is exactly our
   `change_feed` capability axis, used for the safety decision rather than only
   the efficiency decision** — and it is the one thing here FSCrawler has no
   analogue for.
6. Max-docs guard on the PROCESS path (`RequeueOrphansForProcessingStep.java:46-50`).

Gaps worth knowing so we don't copy the bugs:
- **`RequeueOrphansForDeletionStep` has no max-docs guard** while the PROCESS
  step does (`:40-45` vs `:41-50`). If `maxDocuments` truncates the crawl but
  the pipeline still completes cleanly, DELETE deletes everything not reached.
  Asymmetric, and looks unintentional.
- `DEFAULT_FALLBACK_STRATEGY = DELETE` (`GenericSpoiledReferenceStrategizerConfig.java:36-37`)
  — unmapped outcomes, notably `REJECTED`, default to deletion.
- **No count-ratio circuit breaker anywhere.** "Baseline has 100 000 entries and
  this run reached 12" is not suspicious as long as the session completed. This
  is precisely what rclone's `excessDeletes` and bisync's `foundSame` cover, and
  the combination of Norconex's session discipline *plus* rclone's ratio
  tripwire is strictly better than either alone.

### What persists, and where

FSCrawler: local files under `~/.fscrawler/{job}/` — `_checkpoint.json`
(`beans/…/FsCrawlerCheckpointFileHandler.java:38`: `state`, `scanDate`,
`scanEndTime`, `pendingPaths`, `completedPaths`, `currentPath`, counters,
`lastError`, retry count), the legacy `_status.json`
(`beans/…/FsJobFileHandler.java:36`, migrated at `:124`), and the ACL hash
cache. **The index itself is the only record of what was indexed** — there is no
local reference database. Consequence: FSCrawler must query Elasticsearch to
answer "what did I index here last time", which is why its deletion detection is
an ES `term` query and why an ES hiccup silently changes deletion behaviour.

Norconex: the ledger, in a cluster-backed store (MVStore, Hazelcast, or JDBC),
holding one `CrawlerEntry` per reference with both checksums and the status
flags, plus the FIFO queue holding **only reference strings**
(`CrawlerEntryLedger.java:369-374`).

**Norconex having its own reference ledger and FSCrawler not having one is the
same architectural split as bisync-vs-sync in rclone, and it lands the same way
every time: the system that keeps its own state can reason about change, and the
one that interrogates the destination cannot.** Our registry is the ledger. That
choice is well supported by every tool in this review.

---

## 6. Nextcloud and OpenCloud

This is the strategically important section, because Nextcloud is the one system
here that *does* ship AI over files, and it is a plausible answer to "why not
just use Nextcloud?"

Verified directly from source in this section: `nextcloud/server` and
`nextcloud/context_chat_backend` (cloned at HEAD, 2026-08-21), and
`opencloud-eu/opencloud`.

### E2 — Does `oc:fileid` survive rename and move? Yes — including across storages

> **Correction.** An earlier draft of this section claimed cross-storage moves
> mint a new fileid, reasoning from `Common::moveFromStorage` alone. That was
> wrong, and the error is instructive: **the byte-level move and the
> identity-level move are two different layers**, and reading only the storage
> layer gives the opposite answer to reading both. Corrected below, with the
> server's own test as the proof.

**Rename and same-storage move: fileid is preserved.** `Cache::moveFromCache`
(`lib/private/Files/Cache/Cache.php:728+`) does not insert a new row — it
`UPDATE`s the existing `fileid`'s `path`, `path_hash`, and `storage`:

```php
$sourceId = $sourceData['fileid'];
$newParentId = $this->getParentId($targetPath);
…
$query->update('filecache')
    ->set('path_hash', $fun->md5($newPathFunction))
    ->set('path', $newPathFunction)
    ->whereStorageId($sourceStorageId)
    ->andWhere($query->expr()->in('fileid', $query->createParameter('files')));
```

**Folder move is handled exactly as our phase 0 does it, and better.** For a
directory (`Cache.php:761-781`) it computes `getChildIds()`, chunks them to
`IQueryBuilder::MAX_IN_PARAMETERS`, and rewrites every descendant's path with a
single SQL `CONCAT(newPrefix, SUBSTRING(path, len+1))` per chunk. **Every
descendant keeps its fileid; the path rewrite is O(n) rows in O(n/chunk)
statements.** This is a direct, better implementation of our `_move_subtree`,
and it is worth copying the shape: a set-based UPDATE with a string-prefix
substitution rather than a Python loop issuing one update per document.

**Cross-storage move: the fileid is ALSO preserved.** At the *data* layer
`Common::moveFromStorage` (`lib/private/Files/Storage/Common.php:604-645`) does
fall back to copy-then-delete when the storages differ. But the bytes are not
the identity. The cache-level move is a separate layer, invoked by
`Updater::renameFromStorage` (`lib/private/Files/Cache/Updater.php:124-147`)
*after* the data operation:

```php
// Remove existing cache entry to no reuse the fileId.
if ($this->cache->inCache($target)) {
    $this->cache->remove($target);
}

if ($sourceStorage === $this->storage) {
    $this->cache->move($source, $target);
} else {
    $this->cache->moveFromCache($sourceCache, $source, $target);   // <- fileid-preserving UPDATE
}
```

`moveFromCache` also sets the `storage` column when the storage ids differ
(`Cache.php:782-784`), so the row migrates between storages keeping its
`fileid`.

Nextcloud asserts this in its own test suite —
`tests/lib/Files/Cache/UpdaterTest.php:228-257`, which explicitly simulates
copy+delete of the bytes and then checks identity:

```php
// "rename"
$storage2->file_put_contents('bar.txt', 'qwerty');
$this->storage->unlink('foo.txt');
$storage2->getUpdater()->renameFromStorage($this->storage, 'foo.txt', 'bar.txt');
…
$this->assertEquals($cached['mtime'], $cachedTarget['mtime']);
$this->assertEquals($cached['etag'], $cachedTarget['etag']);
$this->assertEquals($cached['fileid'], $cachedTarget['fileid']);
```

with `testMoveFolderCrossStorage` (`:301`) asserting the same for a subtree and
`testMoveCrossStorageMissingTargetParent` (`:259`) covering the
scan-the-parent-first case. The `ObjectStoreStorage` / `setPreserveCacheOnDelete`
machinery (`Common.php:627-634`) exists precisely *because* object names are
`urn:oid:<fileid>` and the cache row must therefore survive the delete.

**So Nextcloud's fileid is a genuinely durable, storage-independent 64-bit
identity within one instance** — it survives rename, same-storage move,
cross-storage move, moves into groupfolders and external storage, object-store
migration, and (via `moveFromStorageSharded`, `Cache.php:1315`) filecache
sharding.

**Where it actually breaks — and this is the list that matters to us:**

1. **Out-of-band change. The dominant failure mode, and the one that matters for
   federation.** A rename performed directly on the backing store — on the SMB
   share, in the S3 bucket, by any writer that is not Nextcloud — is invisible.
   `occ files:scan` then sees a missing path plus a new path, and
   `Scanner::scanFile` only reuses an id when an entry already exists *for that
   path* (`lib/private/Files/Cache/Scanner.php:169`), so it becomes
   remove + add: **a new fileid, a re-embed, and an orphaned index entry.**
   External storage has no change notifications, so this is the *normal* case
   there, not the exception.
2. **Overwriting an existing target destroys the target's id** — the
   `$this->cache->remove($target)` above, comment and all.
3. Delete plus re-upload, and a source that was never in the cache.
4. **No cross-instance identity.** The fileid is instance-local; federated
   shares have no stable id across instances.

The corrected lesson, which is the more useful one: **Nextcloud's identity
durability is excellent, conditional on Nextcloud being the only writer.** It is
an *internal* consistency guarantee maintained by intercepting every mutation,
not a property recovered from observation. A federation layer never has that
luxury — we are by definition not the only writer — which is why our identity
must be reconstructible from *observation* (ids, hashes, pairing) rather than
maintained by *interception*. That is the real architectural distinction between
us and Nextcloud, and it is a much better argument than the one this section
originally made.

### E1 / E4 — Does the AI index survive a rename? Yes — and this is the honest headline

`context_chat_backend` keys its vector store on the **fileid**, not the path.
From source, `context_chat_backend/types.py:82-95`:

```python
def _get_file_id_from_source_ref(source_ref: str) -> int:
    '''
    source reference is in the format "FILES_PROVIDER_ID: <file_id>".
    '''
    if not source_ref.startswith(f'{FILES_PROVIDER_ID}: '):
        raise ValueError(…)
    return int(source_ref[len(f'{FILES_PROVIDER_ID}: '):])
```

with `FILES_PROVIDER_ID = 'files__default'` (`types.py:36`).

The pgvector schema (`context_chat_backend/vectordb/pgvector.py:44-101`):

```python
class DocumentsStore(Base):
    source_id: Mapped[str] = mapped_column(nullable=False, primary_key=True, index=True)
    provider:  Mapped[str] = mapped_column(nullable=False)
    modified:  Mapped[datetime] = …
    chunks:    Mapped[list[UUID]] = mapped_column(ARRAY(UUID))
    __table_args__ = (Index('provider_idx','provider'),
                      Index('source_id_modified_idx','source_id','modified', unique=True))

class AccessListStore(Base):
    uid:       Mapped[str]
    source_id: Mapped[str] = mapped_column(ForeignKey(f'{DOCUMENTS_TABLE_NAME}.source_id', ondelete='CASCADE'))
```

So: a documents table keyed on `source_id` holding an array of chunk UUIDs, and
a separate per-user access list joined at query time with an `ON DELETE CASCADE`.
That is a *good* design. ACLs are enforced by join on `access_list`, not by
filtering after retrieval, and `update_access` / `decl_update_access` /
`update_access_provider` (`vectordb/base.py:102-200`) exist to reconcile share
changes without re-embedding.

**Conclusion: Nextcloud's RAG index survives rename and move — including
cross-storage — and it does so without re-embedding.** We must stop claiming
otherwise. Our VISION.md line — "A renamed file is a new file; derived work is
thrown away" — is true of Onyx and AnythingLLM and **false of Nextcloud
context_chat.** That claim needs correcting, because a technical evaluator will
check it and we will lose credibility on the whole pitch.

The full chain, traced end to end:

1. `context_chat/lib/Listener/FileListener.php:94` — `NodeRenamedEvent` (the
   comment notes "This event is also used for moves") enqueues the target; for a
   folder it recurses over `getAllFilesInFolder()` and enqueues every descendant
   (`FsEventService::onInsert`).
2. `QueueController.php:305-314` builds a `Source` with
   `sourceId = provider + fileid` and `modified = $file->getMTime()`.
3. `check_sources` (below) compares `documents.modified` against that mtime.
4. **A move preserves mtime** — `copyFromStorage(..., $preserveMtime = true)`
   does `touch($target, $mtime)`, and `moveFromCache` never writes the `mtime`
   column. Asserted by `tests/lib/Files/ViewTest.php:1149`
   (`testRenameCrossStoragePreserveMtime`) and by the `UpdaterTest` above, which
   checks `mtime`, `size` **and `etag`**.
5. So the source is judged up to date, and `chain/ingest/injest.py:371` runs
   `_filter_sources()` *before* `__fetch_files_content()` — **the file body is
   never downloaded, parsed, chunked, or embedded.** The only work is
   `update_access(ALLOW, …)`.

`fulltextsearch` is cleaner still: `files_fulltextsearch/lib/Listeners/FileRenamed.php`
calls `updateIndexStatus('files', (string)$node->getId(), IIndex::INDEX_META)` —
keyed on the fileid, and `INDEX_META` is a metadata-only reindex, versus
`INDEX_CONTENT` for a real change and `INDEX_REMOVE` for a delete
(`lib/public/FullTextSearch/Model/IIndex.php:31-71`). Rename never re-extracts.

`recognize` goes further and is the best-behaved of the three: it has a
first-class move action (`lib/Db/FsMove.php`, `FsActionService.php:335`) that
**copies existing face detections to newly-entitled users and removes them from
users no longer entitled** — re-clustering (cheap) but never re-inferring
(expensive). That is the correct additive-*and*-subtractive access update.

**Where derived work IS destroyed, and this is the real gap:** the trash.
`FileListener.php:65` handles `BeforeNodeDeletedEvent` — with a comment
explaining that the cache entry is *not* removed on a move to the trashbin, but
the index entry must be — and calls `delete_source_ids()`, which is a hard
`sa.delete` of the `documents` row and its chunk vectors. No tombstone, no soft
delete. Meanwhile Nextcloud *preserves the fileid* through trash and restore
(`apps/files_trashbin/lib/Trashbin.php:348` uses `moveFromStorage`, restore at
`:593` uses `View::rename`). **Trash a folder, restore it ten minutes later:
every file keeps its fileid, and every embedding must be regenerated from
scratch.** Rename is safe; deletion is not. Compare OpenCloud, which got this
right with a soft-delete flag (`services/search/pkg/bleve/batch.go:86`,
`searchAndUpdateResourcesDeletionState`) plus `Restore`, and hard deletion only
via explicit `Purge`.

And there is no mass-deletion guard: deleting a 100k-file folder enqueues 100k
source deletions batched at `ActionScheduler::BATCH_SIZE = 500`, with nothing
rate-limiting or questioning it. `deleteProvider()` wipes an app's whole corpus,
`UserDeletedEvent` wipes a user's, and **disabling the app purges its index**.
Recovery is `occ context_chat:scan`, which Nextcloud's own docs say may take
"several days", with text extraction explicitly single-instance and CPU-bound.
This is the same finding as everywhere else in this review — **the youngest
system has the fewest deletion guards** — and it is the clearest place our P5
tombstone model is genuinely better rather than merely different.

**But the invalidation rule is mtime, not content.** `check_sources`
(`vectordb/pgvector.py:265-296`):

```python
stmt = (sa.select(DocumentsStore.source_id)
        .filter(DocumentsStore.source_id == source.reference)
        .filter(DocumentsStore.modified < sa.cast(datetime.fromtimestamp(int(source.modified)), sa.DateTime)))
result = session.execute(stmt).fetchone()
if result is not None:
    to_embed.append(result.source_id)
```

Three consequences, and they are exactly our differentiators:

1. **No content hash anywhere.** A touched mtime with identical bytes re-embeds
   the whole document. An mtime bump from a sync client, a metadata-only edit,
   a permission change that writes the file — all pay full embedding cost.
2. **No cross-file dedup.** The same PDF in ten users' folders has ten fileids,
   so it is chunked and embedded ten times. Our `content_objects` +
   `derived_artifacts` collapses that to one. In a corporate corpus where the
   same deck circulates by attachment, this is the dominant cost.
3. **Chunks and embeddings are the only derived artifacts.** There is no
   extracted-text cache, no summary, no page index that a *second* processor
   could reuse. Every derived thing is recomputed from the file. Our processor
   DAG with `requires` is a genuine architectural difference: bumping the
   summariser does not re-run OCR.

Also note the identity is `files__default: <fileid>` — **instance- and
provider-scoped by construction.** There is no representation for "the same
document seen through Dropbox and through Nextcloud," and no cross-instance
stable id even between two federated Nextclouds. Federation of *knowledge* is
not merely unimplemented; it is unrepresentable in that key. (Corroborating
detail: `context_chat`'s `ALLOWED_MOUNT_TYPES` includes
`Files_External\Config\ConfigAdapter` and the groupfolders mount provider, but
**omits** `Files_Sharing\External\MountProvider` — so Nextcloud's own federated
shares are invisible to Nextcloud's own AI.)

### The ACL model is Nextcloud's structural weakness

Worth recording separately, because it is the most defensible criticism of their
RAG and it is not cheaply fixable. The access list is built from
`context_chat/lib/Service/StorageService.php`:

```php
public function getUsersForFileId(int $fileId): array {
    $mountInfos = $this->userMountCache->getMountsForFileId($fileId);
    return array_map(fn($mi) => $mi->getUser()->getUID(), $mountInfos);
}
```

That is **mount-level, not permission-level**, and it is a *snapshot* with no
live check at query time. Nextcloud documents the consequence itself
(<https://docs.nextcloud.com/server/34/admin_manual/ai/app_context_chat.html>):

> "It is thus possible for users who have been denied access to a document via
> the files_accesscontrol app to still gain access via Context Chat."

Groupfolders per-path deny rules are the same class of problem, and if an access
event is dropped or the queue is behind, revoked access still answers queries.
Denormalising a coarse ACL into a vector store is inherent to the design.

Note what this implies for *us*: our `get_permissions` capability axis and the
decision to fetch ACLs per object is the right call, and permission-exact
retrieval — enforced as a pre-filter, at query time, against current ACLs rather
than a snapshot — is a sellable wedge in regulated environments. Their
pre-filter *mechanism* is correct (`pgvector.py:607-642` gathers permitted chunk
ids first, then runs similarity over that set — no post-filter leakage, no top-k
starvation); it is the *data* going into it that is coarse and stale. Copy the
mechanism, fix the input.

### E1 — what actually ships (versions)

Current stable is server **34 / "Hub 26 Spring"** (2026-06-09; 34.0.3 on
2026-08-13). The numbered-Hub naming ended at 31; seasonal names began with 32.
Master is 35.0.0 beta ("Hub 26 Summer", scheduled 2026-09-16, not shipped).
Assistant v4.0.0; context_chat / _backend v5.4.0 / v5.4.1; context_agent v2.8.0;
llm2 v2.8.0; recognize v13.0.0; fulltextsearch 34.0.1. Sources:
<https://nextcloud.com/changelog/>,
<https://docs.nextcloud.com/server/34/admin_manual/ai/overview.html>.

**Nothing is labelled "experimental."** The word does not appear in the AI admin
manual for v30–35. The only caveat is one sentence on Context Chat: "Be prepared
that things might break or be a little rough around the edges." Read that as
"GA with a disclaimer," not "beta."

Three architectural facts that should worry us more than the version numbers:

1. **The RAG ingestion API was promoted into the server's public OCP namespace
   in server 32** — `lib/public/ContextChat/IContentManager.php` (`@since
   32.0.0`), with `IContentProvider`, `ContentItem`,
   `Events/ContentProviderRegisterEvent`. Nextcloud has committed to RAG
   ingestion as a *platform API*. Any app can register a content provider, which
   means third parties extend their index rather than building a competing one.
2. **Context Agent is a LangChain agent with ~28 tool modules and an MCP
   client** — `context_agent/ex_app/lib/all_tools/mcp.py` uses
   `langchain_mcp_adapters.client.MultiServerMCPClient` over admin-configured
   servers, and it exposes an MCP server too. If our differentiation is "we
   expose MCP," so do they, from inside the incumbent.
3. **But Context Chat registers no `ISearchProvider`** (`grep -rn ISearchProvider
   context_chat/lib/` is empty), while fulltextsearch does
   (`fulltextsearch/lib/AppInfo/Application.php:56`). So Nextcloud ships RAG as
   *chat*, not as semantic file search in the search bar. The retrieval surface
   we are building is genuinely unoccupied there.

### OpenCloud

Verified from the clone: `services/` contains
`search`, `thumbnails`, `antivirus`, `postprocessing`, `graph`, `sharing`,
`storage-users`, `collaboration`, and the auth/idm set — **and no AI service of
any kind.**

Its search is classical: `services/search/pkg/{bleve,opensearch,content,query}`,
with content extraction configurable as `basic` or `tika`
(`services/search/pkg/config/content.go:5`):

```go
Type string `yaml:"type" env:"SEARCH_EXTRACTOR_TYPE" desc:"Defines the content
  extraction engine. Defaults to 'basic'. Supported values are: 'basic' and 'tika'."`
```

So OpenCloud in 2026 (v7.4.0, 2026-08-03, Apache 2.0, on a forked reva) is a
keyword/full-text search product — bleve embedded by default or OpenSearch, with
optional Tika — with **no embeddings, no LLM, no RAG, no vector store, no MCP.**
A grep for `embedding|semantic|llm|openai|ollama` across `services/` returns only
false positives.

Its identity model is the CS3 triple `storageid$spaceid!opaqueid`, where
`opaqueid` is a **UUID minted at creation**
(`reva/pkg/storage/utils/decomposedfs/tree/tree.go:136,198`, `n.ID = uuid.New().String()`)
and used as the on-disk node filename; path is not part of identity, and parent
and name live in xattrs. An intra-space move is pure metadata
(`tree.go:230+`: `os.Rename` plus `SetString(prefixes.ParentidAttr, …)` /
`NameAttr`) and the node id is never rewritten.

**But the cross-space case is forbidden outright** (`tree.go:233-241`):

```go
if oldNode.SpaceID != newNode.SpaceID {
    // WebDAV RFC ... says to use 502 (Bad Gateway) ...
    return errtypes.NotSupported("cannot move across spaces")
}
```

So "do ids survive a move between spaces?" is moot — the operation does not
exist. Clients must copy and delete, minting a new UUID and losing all derived
work.

**This inverts the usual story, and it is the sharpest comparison in the
review.** OpenCloud has the cleaner theory — UUID identity, path as mutable
metadata, no filecache to corrupt, plus proper soft-delete/restore in its index.
Nextcloud has the uglier mechanism — an `UPDATE` on `oc_filecache` — and
**strictly stronger real-world durability**, because Nextcloud lets you move a
file from your home into a groupfolder and keeps the id, where OpenCloud returns
"not supported." An elegant model that refuses the operation users actually
perform loses to an ugly one that handles it.

The transferable lessons, both worth acting on:

- **Namespace the provider id.** Our `source_object_id` should be understood as
  `(source_id, provider_object_id)` — never a bare id — and resolution should
  treat a change in the scope half as an identity break requiring hash pairing
  rather than a lookup miss. OpenCloud's triple makes this explicit; Nextcloud's
  bare integer does not, and needs the `storage` column to compensate.
- **Judge an identity model by the operations it supports, not its elegance.**
  The test for our own design is not "is identity representable" but "which
  real-world mutations preserve it, and which quietly do not."

*Caveats:* OpenCloud's corporate backing, enterprise-edition split and
production-readiness claims are not independently verified here. Two of their own
doc strings are stale and were resolved in favour of code:
`fulltextsearch_elasticsearch/README.md:16` says Elasticsearch 8 while
`composer.json` requires `^9.2`, and `services/search/pkg/config/engine.go:10`
still describes bleve as the only supported engine although OpenSearch is fully
implemented.

### E3 — Does a separate federation layer still make sense?

The honest answer requires stating the strongest case against us first.

**The strongest argument AGAINST our product:**

Nextcloud already ships the whole stack — Assistant, context_chat RAG with
per-user ACL enforcement at query time, fulltextsearch, Recognize — self-hosted,
GPL, with a real installed base and an app store. Its embeddings survive renames
because they are keyed on fileid, which is the exact property we claim as our
differentiator. It has External Storage for SMB/S3/WebDAV/SFTP and federation
for other Nextclouds, so "one place to search many sources" is nominally already
solved: mount everything into Nextcloud and let context_chat index it. Our
content-hash dedup and processor DAG are optimisations on top of a product that
already works, and "we cache derived work better" is a feature, not a category.
A buyer who already runs Nextcloud has no reason to run a second system.

**The strongest argument FOR, and I think it holds:**

And it is worse than that: External Storage *is* in the AI crawl scope today.
`context_chat/lib/Service/StorageService.php:29-34` — `ALLOWED_MOUNT_TYPES`
explicitly includes `OCA\Files_External\Config\ConfigAdapter` and the
groupfolders mount provider. Point Nextcloud at SMB/S3/SFTP/WebDAV and Context
Chat indexes it, ACL-scoped, with no new product required.

**The strongest argument FOR, rebuilt on what is actually true:**

1. **Nextcloud's identity guarantee holds only while Nextcloud is the only
   writer.** This is the real seam, and it survives the correction above. The
   fileid is maintained by *intercepting every mutation* — `View::rename` →
   `Updater::renameFromStorage` → `Cache::moveFromCache`. A mutation that does
   not pass through Nextcloud is invisible: `occ files:scan` sees a vanished path
   and a new path, and `Scanner::scanFile` (`Scanner.php:169`) only reuses an id
   for the *same path*, so it becomes remove + add — new fileid, full re-embed,
   orphaned index entry. External storage has **no change notifications**, so for
   every real SharePoint / Dropbox / S3 estate, where Nextcloud is emphatically
   not the only writer, this is the normal case rather than the exception.
   **Interception does not survive federation; reconstruction from observation
   does.** That is the architectural difference, and it is the one we should be
   selling.
2. **Requiring Nextcloud is requiring a migration.** Our thesis is "the system
   of record stays where it is." An organisation on SharePoint plus Dropbox will
   not adopt Nextcloud as a mandatory indexing proxy for both. That is the ECM
   mistake VISION.md already names — wanting to own the repository. Nextcloud is
   a *destination*, not a connector: its native Dropbox and Google Drive backends
   were removed years ago and there is no native SharePoint/Graph connector.
3. **Instance- and provider-scoped identity cannot express cross-provider
   sameness.** `files__default: <fileid>` has no room for it, there is no
   cross-instance id, and Nextcloud's own federated shares are excluded from
   `ALLOWED_MOUNT_TYPES`. Nextcloud federates storage but not knowledge.
4. **Derived work is keyed on the file, not the content.** Full embedding cost
   per copy and per mtime touch; no reuse of extraction across processors; and
   embeddings hard-deleted on *trash* with no tombstone and no mass-delete guard,
   recoverable only by a rescan the docs say may take "several days." At corpus
   scale with real models (Docling, OCR, a local LLM) this is the difference
   between viable and not.
5. **ACL fidelity is a documented, structural weakness** (above): mount-level
   rather than permission-level, and a snapshot rather than a live check, with
   Nextcloud's own manual conceding that denied users can reach content through
   Context Chat. Provably permission-exact retrieval is a real wedge in regulated
   environments.
6. **It is explicitly single-tenant and unscalable at the extraction layer** —
   one context_chat instance per Nextcloud instance, single-instance CPU-bound
   text extraction, llm2 documented as not scalable. Anyone needing multi-tenancy
   or an SLA has nowhere to go inside Nextcloud.
7. **OpenCloud — the credible modern successor, with the cleaner id model — ships
   no AI at all.** The market is not settled.

**Verdict on E3: yes, but the pitch must change, and more than I first thought.**

The differentiator is *not* "renames destroy derived work." Nextcloud disproves
that, keyed on fileid, across storages, with tests. Any deck built on that claim
will be dismantled by the first competent engineer in the room. **Delete it from
VISION.md.** What is left is narrower, true, and defensible:

> Durable identity for sources we do **not** own the write path to — reconstructed
> from observation rather than maintained by interception — with derived work
> keyed on **content**, so identical bytes are processed once, and enrichment
> survives out-of-band reorganisation, deletion, and restore.

Three defensible claims sit under that, and each is evidenced above: (a)
out-of-band change breaks every incumbent's identity, and it is the *normal* case
for federated sources; (b) content-keyed derived work is strictly cheaper than
file-keyed and nobody in this review does it; (c) index durability — tombstones,
mass-deletion guards, restore without re-inference — is a product, and Nextcloud
hard-deletes on trash while OpenCloud has no embeddings to protect.

Note the honest cost of that repositioning: the *rename* story becomes table
stakes rather than a differentiator, and the argument moves to deletion, restore,
and out-of-band mutation. That is a smaller claim, but it is one that survives
contact with the source code.

---

## 7. Cross-cutting synthesis

| | identity unit | rename detection | folder rename | own state | delete guard |
|---|---|---|---|---|---|
| rclone sync | path | hash+size pairing, post-march | none, O(n) | **none** | errors disarm deletes; `--max-delete` |
| rclone bisync | path (`id` column reserved, unused) | none | none | two on-disk listings | ratio abort, all-changed abort, empty-listing abort, `--check-access` sentinels |
| Syncthing | path (interned) | `BlocksHash` pairing at pull time; local only, never a fact | none, 2n+2 index entries | SQLite: files, blocks, blocklists, mtimes | **`.stfolder` marker**, `osutil.IsDeleted` probe, tombstones + version vectors, versioner |
| Perkeep | permanode blobref | **n/a — paths are references, not identity** | **O(1)** | blobs = truth, index = rebuildable | append-only; nothing deletes on scan |
| git-annex | content key | **n/a — name and key are different git objects** | **O(1)** | git-annex branch, union-merged timestamped logs | numcopies + trust levels; two-phase GC |
| FSCrawler | `md5(path)` | none | none, full re-extract | `_checkpoint.json`; index is the record | root-exists check only; **partial listing deletes** |
| Norconex | reference string | none (dedup makes it worse) | none | ledger + baseline ledger | **session/run split**, orphans default to PROCESS, GRACE_ONCE, SOURCE_DELTA |
| Nextcloud | `fileid` (instance-wide) | n/a — interception keeps the id, incl. cross-storage; **lost on out-of-band change** | O(n) rows, one SQL statement, ids kept | `oc_filecache`, pgvector documents+access_list | **none**; embeddings hard-deleted on trash |
| OpenCloud | CS3 `storageid$spaceid!opaqueid` (UUID) | n/a intra-space; **cross-space move refused outright** | O(1) intra-space | decomposedfs nodes + xattrs; bleve/OpenSearch | soft-delete + restore, explicit purge |
| **ours** | `document_id` | id lookup, else hash pairing | phase 0 expansion | registry | **none** |

Two patterns fall out of that table.

**Pattern 1: every system that stores a path as identity needs rename
detection, and every system that doesn't, doesn't.** Perkeep and git-annex have
no rename-detection code at all — not because they solved a hard problem, but
because they never created it. They put the name and the identifier in different
objects. The cost is that they cannot *assign* identity automatically (§3, §4),
which is why they are not products in our space.

**Pattern 2: the systems that have been in production longest have the most
deletion guards, and they are all variations on one rule** — *absence is not
evidence*. rclone: any error disarms deletion. bisync: empty listings, excess
ratios, and no-file-matched all abort; sentinel files prove the tree is the
right tree. Syncthing: a marker directory must exist, and per-file absence is
confirmed by a dedicated probe. Norconex: orphan handling only runs if the
session completed, an aborted run resumes rather than re-baselines, and the
default is to re-verify rather than delete. FSCrawler and context_chat, the two
youngest, have almost none — and have the corresponding bugs (a partial listing
that deletes; embeddings hard-deleted on a trash operation that Nextcloud itself
treats as reversible).

**Pattern 3, which only became visible after correcting §6: there are two
different ways to have durable identity, and only one of them survives
federation.** Nextcloud and OpenCloud maintain identity by **interception** —
they own the write path, so they can update a row or an xattr on every mutation.
Perkeep, git-annex, Syncthing, and the crawlers reconstruct identity by
**observation** — hashes, keys, pairing — because they must. Interception gives a
stronger guarantee where it applies and *no* guarantee outside it: Nextcloud's
fileid survives a cross-storage move it performed and dies on a rename performed
on the SMB share behind its back. A federation layer is never the only writer, so
observation is the only mechanism available to us, and every reconstruction
technique in this document — content hashing, size pre-filtering, pairing
heuristics, tombstone discipline — is load-bearing rather than optional.

---

## F. Verdict

### F1 — Could rclone serve as our connector layer? **PARTIALLY.**

Split the question, because the answer differs sharply by layer.

**As an enumeration + byte-fetch + capability-discovery layer: YES, and we
should seriously consider it.** The evidence:

- `ListJSONItem` (`fs/operations/lsjson.go:19-34`) is almost exactly our
  `SourceObservation`: `Path`, `Name`, `Size`, `MimeType`, `ModTime`, `IsDir`,
  `Hashes map[string]string`, **`ID`**, `Metadata`. And `item.ID` is populated
  unconditionally wherever the backend implements `IDer`
  (`lsjson.go:205-207`) — no flag needed.
- It is available over HTTP: `operations/list` with
  `{recurse, showHash, hashTypes, filesOnly, metadata}`
  (`fs/operations/rc.go:24-48`), plus `operations/stat` for single objects.
- Capability discovery is available over HTTP too: `operations/fsinfo`
  (`docs/content/rc.md:1683-1713`) returns the entire `Features` map as JSON.
  We could read a backend's capabilities at runtime instead of hardcoding a
  `Capabilities` declaration per connector.
- ~70 backends, maintained by someone else, with a conformance test suite.
  Against that, our `connectors/` has three.

That version of the deal — `rclone rcd` as a sidecar; we call
`operations/list` / `operations/fsinfo` / read bytes; our identity engine and
registry keep all state — is genuinely attractive and would collapse the
provider-integration cost of the roadmap.

**As a change-detection layer: NO.** Three findings kill it:

1. **`ChangeNotify` is a cache-invalidation bus, not a change feed.** Signature
   is `func(path string, entryType EntryType)` (`fs/features.go:91-94`) — a path
   and a file/dir flag. **No id, no old path, no event kind, no
   created-vs-deleted.** Our `DocumentEvent` types cannot be reconstructed from
   it.
2. **The cursor is not durable.** `backend/dropbox/dropbox.go:1610-1616` fetches
   the cursor at goroutine start ("get the StartCursor early so all changes from
   now on get processed") and keeps it in memory only. Its sole consumer is
   `vfs/vfs.go:252` — the VFS cache. The docs even concede "some changes might
   not get picked up by the polling function, depending on the used remote"
   (`docs/content/rc.md:2482-2484`). We persist the Dropbox/Graph cursor in the
   same transaction as the batch specifically so a restart replays instead of
   skipping; adopting rclone here would trade delta semantics for poll-and-hope.
3. **Only 7 real providers implement it** — box, drive, dropbox, onedrive,
   pcloud, pixeldrain, huaweidrive (the other 8 of 15 are wrapping backends).
   Not local, not s3, not sftp, not webdav.

**What we would lose by adopting rclone wholesale**, stated plainly: durable
delta cursors; provider tombstones (rclone has no concept of a delete event —
only "absent from a listing"); the folder-identity signal that makes our phase 0
work (a directory rename arrives as an unordered set of path notifications);
permissions/ACLs (no axis for them at all); and the ability to make one
provider-specific accommodation, since 70 backends of normalisation is exactly
what erases the asymmetries our identity engine needs to see.

**Recommendation:** a hybrid, and structure the codebase for it now. Keep
`ChangeBatch` / `list_changes(cursor)` as the contract. Write **one** connector,
`RcloneConnector`, that declares `change_feed=False` and implements
`list_changes` as a full snapshot over `operations/list`, deriving capabilities
from `operations/fsinfo`. That buys ~70 sources at tier 2/3 in one connector.
Keep hand-written connectors only where a real delta feed exists and matters —
Dropbox, Graph, Drive — which is where tier 1 lives and where our identity
engine earns its keep. This is exactly the architecture our layering already
permits: the connector boundary is narrow enough that rclone can sit behind it.

### F2 — Should we adopt Perkeep-style content addressing / permanodes? **NO — but steal two specific things.**

The decisive argument is not cost or complexity. It is that **the permanode
model does not solve the problem we have.**

Perkeep gives you a beautiful way to *represent* durable identity and no way to
*assign* it. Its two options are:

- a **random** permanode — identity survives content edits (`set-attribute
  camliContent`), but a fresh one is minted on every `pk-put` run, so there is
  no re-identification of "the file I saw last crawl"; or
- a **planned** permanode keyed on the content digest
  (`cmd/pk-put/files.go:694-712`, `NewPlannedPermanode`, fixed signing time
  `time.Unix(0,0)`) — identity survives renames and dedups perfectly, but **an
  edit mints a new identity**, which is fatal for documents.

Neither is durable identity for a mutable document under a changing path, which
is the entire problem. And its own crawl-side change detection is a stat cache
on `(pwd, filename, os.FileInfo)` (`cmd/pk-put/cache.go:36-53`) — path + size +
mtime, the same heuristic as everyone else. Adopting permanodes would buy
representation and leave the resolution problem exactly where it is, while
costing us: a fold-on-read for every attribute (hence `pkg/index/corpus.go`, a
full in-RAM materialisation — i.e. rebuilding our relational registry *in
addition to* the blob store), unbounded claim growth with no compaction path, a
GPG signature per mutation, and the loss of SQL joins and FK integrity for
questions like "which documents have embeddings but no summary."

The convergent evidence is worth stating: **Perkeep and git-annex independently
arrived at "timestamped append-only assertions, folded on read", and both did it
to get multi-writer merge without a coordinator.** We are single-writer per
source. We are paying that model's costs for a benefit we do not need.

**Two things to steal, both cheap:**

1. **Make the event log authoritative and the tables a projection — at least for
   identity.** Perkeep's "you can lose your index at any time; re-replicate and
   it rebuilds" (`doc/overview.md:146-150`) is a property we can have for free
   by asserting and *testing* that `documents` + `document_locations` +
   `document_versions` are reconstructible from `document_events`. Today they
   are the truth, so an identity bug is unrecoverable. A test that rebuilds the
   registry from the event log and asserts equality would make P6 load-bearing
   instead of decorative.
2. **Store parentage as a reference, not a denormalised path.** Perkeep's
   `camliPath:<name> → permanode` and git-annex's name/key separation are why a
   folder rename is O(1) for both. If `document_locations` held
   `(folder_id, name)` and materialised the path on read, a folder rename would
   be one row update instead of n, and phase 0 would exist only to *emit*
   events rather than to rewrite state. Nextcloud shows the intermediate
   position — keep the denormalised path but rewrite it set-based in SQL
   (`Cache.php:761-781`, `CONCAT(newPrefix, SUBSTRING(path, len+1))`), which is
   the cheap version of the same fix.

### F3 — The top three mechanisms to copy

**1. A mass-deletion circuit breaker, in layers. (Highest priority; we have literally none.)**

Our `_absent_documents` (`src/kb/identity.py:133-142`) is:

```python
if batch.is_full_snapshot:
    return [d for d in self.r.active_documents(self.source_id) if d.document_id not in matched]
```

An empty listing tombstones the entire source. A partial listing tombstones
everything unlisted. A WebDAV connector that returns 200-with-no-entries on an
expired token wipes the catalogue. There is no guard anywhere, and P5's "nothing
is destroyed" does not save us — the derived artifacts survive, but every
document goes to `DELETED`, retrieval loses the corpus, and a subsequent
successful sync creates *new* documents via phase 5 unless the tombstone
restore-path matches, so we may also mint fresh identities for the whole corpus.

Copy, in this order:

- **`is_full_snapshot` must mean "I enumerated this container completely."**
  Right now it means "this batch was not a delta." Connectors must set it only on
  a provably complete enumeration, and any swallowed listing error must clear it.
  This is FSCrawler's exact bug (`FsLocalPlugin.java:162-176` swallows
  `Files.list()` failure and returns a partial list into a deletion decision) and
  the cheapest thing to get right.
- **Errors disarm deletion** — rclone's `fs.ErrorNotDeleting`
  (`fs/sync/sync.go:623-640`, `fs/fs.go:44`). If any observation in the batch
  errored, skip phase 6 entirely and report it.
- **Ratio tripwire** — bisync's `excessDeletes` (`cmd/bisync/deltas.go:544-561`):
  refuse when `deleted / previously_active` exceeds a threshold, requiring an
  explicit override.
- **"Nothing matched" tripwire** — bisync's `foundSame`
  (`cmd/bisync/deltas.go:250-254`, `operations.go:356-368`). If *no* document in
  the batch resolved to a known document, abort. This is the guard that catches
  a provider changing its id scheme or ETag algorithm — the failure that would
  otherwise re-extract and re-embed the entire corpus. For us the cost of that
  mistake is a GPU bill, not a re-upload.
- **Empty-listing abort** — `checkListing` (`cmd/bisync/listing.go:402-410`).
- **A `MISSING` state distinct from `DELETED`.** Our `DocumentStatus` has only
  `ACTIVE` and `DELETED` (`src/kb/registry/models.py:47-51`). Norconex's
  `GRACE_ONCE` (delete only if bad on two consecutive runs) and git-annex's
  "deletion requires positive evidence" both argue for an intermediate state:
  absent-from-one-listing ⇒ `MISSING`; absent again, or an explicit provider
  tombstone ⇒ `DELETED`. Two strikes, and the inspector can show the difference.

**2. Norconex's session/run split, plus Syncthing's folder marker.**

These are the two mechanisms that convert "we have guards" into "we are
structurally safe."

- **Session vs. run** (`CrawlerRunInfoResolver.java:139-176`,
  `CrawlerEntryLedgerBootstrapper.java:180,233`,
  `LocalPipelineManager.java:63-87`): reconciliation happens only at *session
  completion*; an interrupted run resumes the same session rather than
  establishing a new baseline; and any reference *touched at all* — including
  with an error — is exonerated from orphanhood. Our sync is a single
  transaction per pass with no notion of "this pass completed cleanly enough to
  draw conclusions from absence." It should have one, and deletion should be
  gated on it.
- **A sentinel in the tree** — Syncthing's `.stfolder` marker
  (`lib/config/folderconfiguration.go:37,236-243`) with the error message
  `"folder marker missing (this indicates potential data loss…)"`, checked in
  `getHealthErrorWithoutIgnores` (`lib/model/folder.go:379`) *before* scanning;
  and rclone bisync's `--check-access` / `RCLONE_TEST` files
  (`cmd/bisync/operations.go:495-529`) asserting the same sentinel set is
  visible on both sides. **This catches the failure an empty-listing check
  cannot: the listing succeeded but returned the wrong tree** — a re-pointed
  mount, a narrowed SharePoint sync scope, a credential now scoped to a
  different drive. For a federation product where a source's root can silently
  move, this is worth the small ugliness of writing a marker object per source.
- **Also from Norconex: use the `change_feed` axis for the safety decision, not
  just the efficiency one** (`changeDiscovery: SOURCE_DELTA`,
  `CrawlerConfig.java:91-104`). On a delta-feed source, absence from a listing
  is *never* evidence of deletion; only an explicit tombstone is. Our
  `_absent_documents` already branches on `is_full_snapshot`, so this is close —
  but the rule should be stated as an invariant and tested.

**3. Make hash pairing cheaper and less ambiguous — because for us it is the
primary mechanism, not a fallback.**

The §6 correction changes the priority of this item. Nextcloud shows that a
provider id survives everything *the provider mediates*, and nothing it does
not. Every source where we are not the only writer — which is all of them — will
present us with out-of-band renames that arrive as a vanished path plus a new
path, **even on a tier-1 provider with stable ids**, whenever the provider's own
scanner re-identified the file rather than tracking the move. Hash pairing is
therefore not just the tier-3 fallback our architecture describes; it is the
mechanism that catches the dominant real-world failure mode on every tier. Two
consequences:

- **Run phase 3 even when `stable_object_id` is true.** Today
  `src/kb/identity.py:96` gates it on `if not self.caps.stable_object_id`. But a
  tier-1 provider that mints a new id (out-of-band move, delete-and-reupload,
  a copy+delete performed by some other client) falls straight through to
  delete + create with no pairing attempt. The gate should be on *whether
  anything went unresolved*, not on the capability. Cheap to change, and it
  closes the gap the Nextcloud finding exposes.
- Content-hash pairing is what makes identity survive a writer we do not
  control. That is now the load-bearing claim in the pitch, so it deserves the
  strongest implementation we can give it.

Our `_pair_moves` (`src/kb/identity.py:185-209`) hashes **every** unresolved
observation — `h = obs.content_hash or (self.hasher(obs) if self.hasher else None)`
— which on a tier-3 provider means downloading every new file in the batch just
to look for a move. And it resolves ambiguity by iterating `sorted(unresolved,
key=lambda o: o.path)` against a `claimed` set, i.e. arbitrarily.

From rclone's `makeRenameMap` (`fs/sync/sync.go:849-870`) and
`popRenameMap` (`sync.go:815-846`):

- **Size as a free pre-filter.** Build the set of sizes among absent documents
  first; only hash an unresolved observation whose size is in that set. rclone
  does exactly this and it turns "hash everything" into "hash the plausible
  few." On a tier-3 provider this is the difference between a move-detection
  pass that downloads the batch and one that downloads almost nothing.
- **Composable strategies rather than hash-only** —
  `parseTrackRenamesStrategy` (`sync.go:750-768`) as a bitmask over
  `hash | modtime | leaf`, with size always on. `leaf` (basename) is free and
  disambiguates the common case where five identical files move at once; and it
  is the *only* strategy available when the provider's hash is over a
  transformed representation (Dropbox Paper, Google Docs export) — rclone hit
  this with crypt backends (`docs/content/docs.md:2796`) and we will hit it with
  exported formats.
- **Break ties deliberately, and record when you couldn't.** Both rclone and
  Syncthing (`popCandidate`, `folder_sendrecv.go:517-524`) pick arbitrarily,
  which is harmless for a byte-mover and *not* harmless for us: a wrong pairing
  attaches a document's entire history to the wrong successor. Prefer
  same-basename, then same-parent-folder, then same-modtime; and when the
  candidates remain indistinguishable, emit delete + create rather than a
  coin-flip `Moved`. **A missed move is recoverable; a wrong move is silent
  corruption of the audit trail.**
- **From Syncthing: make the degradation path content-addressed, not binary.**
  When the rename shortcut misses, Syncthing still finds most blocks locally via
  the `blocks` table (`copyBlock`, `folder_sendrecv.go:1444`), so a missed
  rename costs a little rather than everything. Our analogue: even when we
  *fail* to pair a move and emit delete + create, the new document's content hash
  hits `content_objects` and every artifact is reused. That already works — but
  it is worth asserting in a test, because it is the property that makes our
  failure mode cheap, and it is the strongest single argument for keeping
  `derived_artifacts` keyed on content rather than on document.

**Two smaller things worth doing, both from rclone's `Features`:**

- Add the capability axes we are missing, each with a real consequence:
  `partial_uploads` (set on local, sftp, ftp, smb, azurefiles — precisely our
  scan-based connectors; without it we will hash a half-written file, mint a
  content version, and run the whole pipeline twice), `case_insensitive` (19 of
  70 rclone backends, including SharePoint/OneDrive — without it `a.pdf → A.pdf`
  produces spurious rename events on some providers and none on others),
  `duplicate_paths` (Drive allows two objects at one path, breaking our
  one-current-location invariant), `modtime_precision` (Dropbox and SFTP are
  1 second, `backend/dropbox/dropbox.go:1323`, `backend/sftp/sftp.go:1718`; we
  have no modify window), and **`hash_types` as a set** rather than a single
  global algorithm — rclone computes `commonHash` as the intersection of two
  backends (`sync.go:246`), and without that concept our cross-provider dedup
  silently never fires between a Dropbox source and an S3 source.
- Adopt `Features.Disable(name)` (`fs/features.go:217-260`) — a runtime override
  list so a capability can be switched off in config when a provider's
  server-side behaviour is broken this week, without a release. Also adopt
  `Features.Enabled()`-style introspection: our inspector wants exactly that map.

**One idea evaluated and rejected:** stamping our `document_id` into
provider-side custom metadata, which would make identity durable by fiat. Not
viable on our primary targets — `UserMetadata` is true on only s3, azureblob,
drive, internetarchive, huaweidrive (plus wrappers) out of 70 rclone backends;
OneDrive declares `ReadMetadata: true, WriteMetadata: true, UserMetadata: false`
(`backend/onedrive/onedrive.go:1142-1144`) and Dropbox declares none of the
three. It would also violate "never touch the originals." Worth revisiting only
as a tier-1 optimisation for S3/Drive sources.
