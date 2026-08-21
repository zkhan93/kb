# PyPI near-matches — code-level deep dive

Adversarial review of 8 small PyPI packages whose *positioning* is close to ours.
Method: PyPI JSON API for metadata/release history, pypistats for downloads,
sdist downloaded and unpacked for every package (all 8 sdists obtained), source
read directly. READMEs were checked *against* the code, not trusted.

Our thesis under test: **durable file identity across changing external storage**
— rename/move must not destroy derived work (extraction, summaries, embeddings),
deletes are tombstones, identical content is processed once.

Baseline numbers (2026-08-21):

| Package | Latest | Releases | Downloads/mo | Repo | Stars | Py LOC (sdist) | Test files |
|---|---|---|---|---|---|---|---|
| agentf | 0.2.1 (2026-04-29) | 3 | 26 | github.com/canmengfly/AgentForge | 1 | 6,787 | **0** |
| kbforge | 0.8.0 (2026-08-21) | 8 | 587 | github.com/flyersworder/kbforge | 1 | 3,690 | 25 |
| mnemosyne-connectors | 0.1.0 (2026-06-14) | 1 | 15 | **404 — repo does not exist** | — | ~0 | 1 |
| ingestlib | 1.2.0 (2026-07-28) | 13 | 983 | github.com/LangModule/ingestlib | 4 | 13,897 | 98 |
| muleline | 0.1.0 (2026-03-07) | 1 | 19 | gitlab.com/ArchonAGI/muleline | — | 4,480 | 0 |
| bizon | 0.5.3 (2026-08-20) | 46 | 5,282 | (see section) | — | 12,190 | 54 |
| infona-client | 0.1.22 (2026-08-21) | 4 | 288 | github.com/infona-ai/infona-oss | 4 | 148,315 | 0 in sdist |
| neumai | 0.0.40 (2024-01-07) | 40 | 176 | github.com/NeumTry/NeumAI | 867 | 5,141 | 0 |

---

## 1. agentf — "Self-hosted AI knowledge platform with 27 data source connectors"

**S1. Real but abandoned hobby project, and the headline number is wrong.**
6,787 LOC of coherent FastAPI + Chroma/pgvector + Jinja admin UI — not vapor,
someone wrote a working app. But: **zero test files** in the sdist, 1 GitHub
star, 26 downloads/month, 3 releases all inside 6 days (2026-04-24 → 04-29),
last repo push 2026-04-29 — dead for ~4 months. The docs are unusually good for
the size (`docs/datasources.md` is 227 lines of per-connector config), which is
what makes the code gap below notable.

**S2. Yes, it syncs incrementally — but every connector is a full listing with a
client-side timestamp filter.** `sync_incremental(cursor)` exists on all
connectors and a persisted cursor drives an APScheduler job, so it is not
upload-only. But no connector uses a provider delta/changes API.

### E. The "27 connectors" claim, verified

- **25 connector modules** on disk (`src/core/connectors/*.py`), **26 enum
  values** in `DataSourceType` (`src/core/models.py:56-84`) — mysql and postgres
  both map to the shared `sql_connector.py`. The README says 27 in three places
  (`README.md:39`, `:78`, `:140`) and `docs/datasources.md:3`. **The number is
  inflated by one and there is no 27th anything.**
- **Depth is thin, and the mix is misleading.** Of 26 types, **12 are
  SQL/OLAP/NoSQL row-dumpers**, not document sources: tidb, oceanbase, and doris
  are 49–51-line pass-through shells that instantiate `SQLConnector` and stamp
  `doc.metadata["source_type"]` (`tidb_connector.py:22-45` — the entire class).
  Real distinct connector count for *file/document* storage: 4 object stores
  (S3/OSS/COS/OBS, ~100-125 lines each, S3 and OSS explicitly "mirrors the
  OSSConnector design"), 6 doc platforms (Feishu, DingTalk, Tencent Docs,
  Confluence, Notion, Yuque), 2 code hosts, SharePoint, Google Drive.
- **Two of them cannot even see a whole drive.** SharePoint lists
  `/drive/root/children` (`sharepoint_connector.py:66-93`) and Google Drive
  queries `'{folder_id}' in parents` (`google_drive_connector.py:73-95`) — both
  are **single-level, non-recursive listings**. A SharePoint site with
  subfolders is silently mostly-invisible. That is not a connector, it is a
  demo.

Verdict on E: **overclaim.** 25 files / 26 types dressed as 27, roughly half of
them a shared SQL shell, and the two enterprise file providers that matter most
don't recurse.

### A. Identity

- **A1 — no durable id; it is a hash of the address.**
  `_make_id(text) = sha256(text)[:16]` (`document_processor.py:27-28`). Object
  stores hash the path: `doc.doc_id = _make_id(f"s3:{bucket}:{key}")`
  (`s3_connector.py:81`), same pattern in oss/cos/obs. Uploaded files hash
  filename + first 100 bytes: `_make_id(filename + content[:100])`
  (`document_processor.py:49`) — **filename is part of the id, and only the
  first 100 characters of content**.
  Two connectors do better *by accident of the API*: Drive uses
  `_make_id(f"gdrive:{f['id']}")` (`google_drive_connector.py:132`) and
  SharePoint `_make_id(f"sharepoint:{site_id}:{item_id}")`
  (`sharepoint_connector.py:141`) — provider-stable ids.
- **A2 RENAME.** Object stores: **new document, old one orphaned forever** (no
  deletion detection, see B). Drive/SharePoint: id survives — but the doc is
  still deleted and fully re-embedded, because the ingest loop is
  unconditional: `delete_document(doc.doc_id, col); add_document(doc, col)`
  (`datasources.py:342-343`). **Derived work is always recomputed. There is no
  content hash anywhere in the codebase** (grep for `content_hash|dedup` returns
  only a docstring about "deduplicated document summaries" in the list endpoint,
  `vector_store.py:85`).
- **A3 MOVE.** Object stores: new key ⇒ new `doc_id` ⇒ duplicate, orphan left.
  Drive/SharePoint: id survives, work still recomputed. Note S3's mtime filter
  also breaks here — a moved object gets a fresh `LastModified`, so it re-enters
  as a new doc.
- **A4 FOLDER RENAME.** Object stores: **every key under the prefix changes ⇒
  the entire subtree is re-ingested as brand-new documents while every old
  document stays in the index.** Worst case in the whole review. Plus, if the
  configured `prefix` was the renamed folder, the source simply goes empty and
  nothing is cleaned up.
- **A5 DELETE→RESTORE.** No tombstones, no soft delete, no deletion detection at
  all. A delete at the provider is *invisible* — the chunks stay searchable
  forever. Restore = re-ingest from scratch. The only deletes are manual
  operator calls (`documents.py:77`, `me.py:138`).
- **A6 DUPLICATE.** **Nothing is deduplicated.** Not bytes, not chunks, not
  embeddings. The same PDF in two buckets is parsed and embedded twice. There is
  no content-addressed store.

### B. Sync

- Delta: **none**. Every connector does a full remote listing each run and skips
  client-side on timestamp: `if obj_mtime <= since_mtime: continue`
  (`s3_connector.py:69`). Cost is O(all objects) per sync, forever.
- Cursor: a JSON blob in one text column, `DataSource.sync_cursor`
  (`models.py:113`). Contents are trivial: `{"last_mtime": float}` for object
  stores, `{"last_iso": "<wall-clock now at sync start>"}` for Drive/SharePoint.
  Using *local* wall clock rather than a provider change token is a lost-write
  race.
- Push/webhooks: none. APScheduler interval polling only (`scheduler.py:24-39`).
- Deletion detection / reconciliation: **neither.** `doc_count` is even
  incremented by `indexed` on every incremental run (`datasources.py:349`), so
  the displayed count drifts upward without bound on re-syncs — a small but
  telling bug.

### C. History

None. **There is no document table at all** — `models.py` has only User,
APIToken, DataSource, SystemConfig. Documents exist solely as chunks in the
vector store. No location history, no versions, no tombstones.

### D. Architecture

Derived work is tied to the vector-store rows keyed by `doc_id`, never cached by
content hash. Enrichment is not pluggable (a fixed `parse_file` switch on
extension in `document_processor.py`). Connector interface is small
(`test_connection` / `sync_documents` / `sync_incremental`) but each connector
re-implements auth, listing, and threading by hand — the copy-paste is visible
across the four object stores. Providers: SharePoint **yes** (shallow),
Dropbox **no**, Box no, OneDrive no.

**Verdict: not a competitor.** Same *positioning* sentence as us, and it is the
best confirmation yet that the positioning is being reached for. But it solves
none of the identity problem: id = hash(path) for object storage, no content
hash, no dedup, no deletion detection, no tombstones, no document table, full
re-embed on every touch. Abandoned, untested, and it overclaims its own
connector count.

---

## 2. kbforge — "Agent-first knowledge bases, forged from your systems of record"

**S1. Real, unusually well-reasoned, and honest about what it isn't — the single
highest-quality codebase in this review.** 3,690 LOC with **25 test files** (a
~1:1 test-to-source ratio), CI badge, an 900+-line `docs/architecture.md` with
numbered laws and ADRs, 8 releases, pushed *today* (2026-08-21), 587
downloads/month. The code comments are the good kind — they document *why*,
including known defects (`local_files.py:120-125` admits deletions are not
detected). It does not overclaim: the README's own Status section says "Alpha —
a working walking skeleton" and "Not built yet: a credentialed system-of-record
connector."

**S2. It has real incremental machinery but syncs from nothing external yet.**
Two connectors ship: `local_files` (a self-described "fixture", full rescan,
cursor unused) and `git_commits` (`git log`, real `last_sha` watermark). **Zero
storage providers, zero credentialed connectors.** "Systems of record" is
aspiration in the blurb, not code.

It survives the screen on quality, so the full rubric:

### A. Identity

- **A1 — no durable id. `doc_id` is the path.**
  `local_files.py:157`: `doc_id = f"{_SYSTEM}:{native_id}"` where
  `native_id = path.relative_to(root).as_posix()` (`:135`). `git_commits`
  uses the commit SHA (`git_commits.py:138`) — immutable, but commits are
  append-only and never renamed, so identity is free there rather than solved.
- **A6/A1 — the sharpest finding: `content_hash` is not a content hash.**
  `canonical.py:content_hash()` hashes a payload that **includes `doc_id`**
  alongside title/text/structured/relations/deleted. Since `doc_id` is the path,
  **two byte-identical files at different paths hash differently, and the same
  file at a new path hashes differently.** Content-addressed reuse is
  structurally impossible in this design. Nothing is deduplicated — not bytes,
  not chunks, not synthesized concepts.
- **A2 RENAME → worst case, and both halves fail.** New path ⇒ new `doc_id` ⇒
  `diff()` reports `added` (`mirror.py:56`, `prev is None`), so the concept is
  re-synthesized from scratch (LLM synthesis included). The old document is
  **not** removed: `local_files.kbforge_fetch` never emits a tombstone, and
  `diff()` deliberately refuses to infer one from absence
  ("Deletions are explicit tombstones; absence never implies one",
  `mirror.py:47`). Result: a rename **duplicates** the concept and strands the
  old one indefinitely. The connector's own comment concedes this.
- **A3 MOVE.** Identical to A2 — path is the id.
- **A4 FOLDER RENAME.** Every `native_id` under the folder changes ⇒ the whole
  subtree is re-synthesized as new concepts, every old concept stranded. Also
  costly beyond the recompute: concept bundle paths are derived from
  `<system>/<native_id>` (`architecture.md:799`), so the emitted bundle churns
  completely.
- **A5 DELETE→RESTORE.** Tombstones exist as a *protocol* (`CanonicalDocument.
  deleted`, `ChangeSet.removed`, `assert_fetch_contract` forbids a tombstone from
  an incomplete fetch — a genuinely good rule) but **not as persisted state**:
  `commit()` does `slot.unlink(missing_ok=True)` for a tombstoned doc, and
  `load_all`'s docstring states "the mirror only ever stores live documents"
  (`mirror.py:36-39`). A tombstone is a transient in-flight signal, then a hard
  delete. Restore ⇒ `added` ⇒ full recompute. Neither shipped connector can even
  produce a tombstone.
- **Grep confirmation:** `docs/architecture.md` (900 lines of design rationale)
  mentions "tombstone" 12 times and **rename/move zero times.** Identity across
  a moving address is simply not on this project's map.

### B. Sync

- Delta: `git_commits` only (`<last_sha>..<ref>`, `git_commits.py:85,118`).
  `local_files` full-rescans and ignores the cursor by design.
- Cursor: a real one, and the *best* cursor design in this review — a typed
  `Cursor{connector, payload, systems}` (`models.py`), persisted per
  connector **per config instance** at
  `state/cursor-<connector>-<hash(config)>.json` (`pipeline.py:94-127`), so two
  instances of one connector can't clobber each other. Payload is opaque to core
  and interpreted only by the owning connector — correct layering.
- Push/webhooks: none. Deletion detection: none in either connector.
- Reconciliation: yes, and thought through — a no-op gate (`ChangeSet.is_noop`,
  so an unchanged run opens no merge request), plus commit-after-successful-
  publish only, so a failed publish never leaves the mirror ahead of the bundle
  (`mirror.commit` docstring).

### C. History

Version history is **delegated to git** — the output is a bundle published as a
GitHub/GitLab merge request (`publishers/github.py`, `gitlab.py`), so the KB's
history is the repo's history. Clever and cheap. But no *location* history: no
`doc_id` ever has a previous address recorded, because a new address is a new
document.

### D. Architecture

Derived work (synthesized concepts) **is** reused — synthesis is scoped to
`changed_docs = added | modified` (`pipeline.py:277`), so unchanged documents are
not re-synthesized. That reuse is keyed on `anchor.content_hash`, which as shown
is path-dependent, so it survives an edit-in-place but never a rename. Enrichment
is genuinely pluggable via `pluggy` hookspecs (`hookspecs.py`, `pluggy>=1.5` is
the *only* non-pydantic runtime dep) with two synthesizers (deterministic stub,
opt-in grounded LLM) — the cheapest connector interface here.
Providers: Dropbox no, SharePoint no, S3 no, **none**.

**Verdict: not a competitor — adjacent, and the closest thing to a peer in
design taste.** Different layer and different output: kbforge produces an *OKF
markdown bundle via a merge request* from systems of record; it is a KB
*producer/publisher*, not a file-identity substrate. It has the diff/cursor/
no-op/tombstone-protocol half and is missing exactly our half — a durable id, a
true content hash, persisted tombstones, and any storage provider at all. Worth
watching (shipped 5 releases in 4 weeks) and worth reading; not prior art on
identity. Its `content_hash`-includes-`doc_id` decision is a concrete mistake we
should point at when justifying ours.

---

## 3. mnemosyne-connectors — "incremental sync, content deduplication"

**S1. Vapor, and provably so: the package contains no code.** Not "thin" —
**empty**. The wheel (`mnemosyne_connectors-0.1.0-py3-none-any.whl`) unzips to
*four dist-info files and three licences*: zero `.py` modules.
`top_level.txt` is an **empty file**. The sdist contains exactly one Python file,
`tests/test_manager.py`, which imports `BaseConnector, ConnectorConfig,
ConnectorManager, MemoryItem, ConnectorStatus` from a module that **does not
exist in the distribution** — the package's own test cannot import. `pip install
mnemosyne-connectors` installs nothing usable.

Every external reference is dead:
- Repository `github.com/synet-systems/mnemosyne` → **404**.
- `mnemosyne.geasslabs.xyz` (Homepage) → **does not resolve**.
- `docs.geasslabs.xyz/mnemosyne-connectors` (Documentation) → **does not
  resolve**.
- Declares a hard runtime dependency on `mnemosyne-sdk>=0.1.0`, a separate
  package by the same author.

One release, 15 downloads/month. The README hedges — "The 0.1.0 release ships the
`BaseConnector` interface and `ConnectorManager`" — but it does not ship even
that.

**S2. Cannot be assessed. There is no code to assess.**

**Screened out. Verdict: vapor — the strongest overclaim in this review.** The
PyPI blurb sells five named connectors, incremental sync, content deduplication,
and per-source chunking strategies. The artifact behind that sentence is an empty
wheel and three dead domains. Named connectors are gated behind extras
(`[github]`, `[gdrive]`, `[notion]`, `[all]`) that install third-party libraries
and no integration code. Useful only as evidence that our positioning sentence is
being *claimed* in this space faster than it is being built.

---

## 4. neumai — "Package containing connectors for Neum AI" (the cautionary tale)

**S1. Real, once well-known, now dead — and the company is gone.** 5,141 LOC,
40 releases, **867 stars / 50 forks** (by far the most traction here), a clean
plugin architecture (DataConnectors / Loaders / Chunkers / EmbedConnectors /
SinkConnectors + factories). But: **zero test files**, last commit
**2024-01-15**, last release 2024-01-07 — ~2.5 years dead. 9 open issues, repo
not even archived (nobody is home to archive it). **`https://neum.ai` returns
404** — the domain the repo still lists as its homepage is gone. 176
downloads/month is residual tutorial traffic.

What happened: a Seattle 2023-founded, funded startup selling "data
infrastructure for RAG" — pipelines converting sources into vector embeddings —
that stopped committing 4 months after launching the OSS framework and whose site
is now dark. No acquisition or shutdown announcement is findable. The lesson
relevant to us: **the "sync your sources into a vector DB" framing was already
tried at seed scale and did not hold.** 867 stars did not save it. Being a
pipeline-shaped commodity between S3 and Pinecone is not a defensible position;
that is precisely the layer that got absorbed by the vector DBs and the
framework vendors. Our differentiation has to be the identity substrate, not the
pipeline.

**S2. Yes — real external sync, and the most honest delta design of the dead
packages.** `DataConnector` (an ABC) mandates *both*
`connect_and_list_full()` and `connect_and_list_delta(last_run: datetime)`
(`neumai/DataConnectors/DataConnector.py:47-53`), plus per-connector
`schedule_available` / `auto_sync_available` capability flags and a
`TriggerSyncTypeEnum {delta, full, event_based}`. 8 connectors: S3, Azure Blob,
SharePoint, Supabase Storage, Postgres, SingleStore, local file, website.

Survives the screen (architecturally instructive even though dead):

### A. Identity
- **A1 — no durable id; and SharePoint's is actively dangerous.**
  `CloudFile(file_identifier, id, ...)` has an explicit id field
  (`Shared/CloudFile.py`) — the right *shape*. But S3 sets both to the object
  key: `CloudFile(file_identifier=obj.key, id=obj.key)`
  (`S3Connector.py:98,129`). SharePoint sets `id=file_name` — **the bare
  filename, not even the path** (`SharepointConnector.py:96,127`), so
  `a/report.pdf` and `b/report.pdf` collide onto one document and overwrite each
  other. Microsoft Graph hands it a stable `item['id']`, which the code reads
  (`:100`) for folder recursion and then **throws away** for identity.
- **A2/A3 RENAME + MOVE.** New key ⇒ new `id` ⇒ new document, all chunks
  re-embedded; the old vectors survive as orphans because deletion is only ever
  explicit (`delete_vectors_with_file_id`). Chunk ids compound it:
  `NeumDocument(id=doc.id + "_" + str(i))` (`Chunkers/RecursiveChunker.py:66`) —
  **every chunk id embeds the path**, so a rename invalidates the entire chunk
  set by construction.
- **A4 FOLDER RENAME.** Whole subtree re-embedded, whole old subtree orphaned.
  For SharePoint, a folder rename changes *nothing* (id is the filename alone) —
  which sounds like a pass and is actually the collision bug wearing a disguise.
- **A5 DELETE→RESTORE.** No tombstones. `is_deleted` exists but on the
  **Pipeline** object (`Pipelines/Pipeline.py:80`), not on documents.
  `connect_and_list_delta` returns only files with `lastModifiedDateTime >
  last_run` (`SharepointConnector.py:125`) — a delta that **cannot express a
  deletion**. Sinks expose `delete_vectors_with_file_id(file_id)`
  (`SinkConnectors/SinkConnector.py:40`) for callers, and Qdrant's
  implementation just `raise Exception("Qdrant doesn't have support to delete
  vectors by metadata")` (`QdrantSink.py:64-65`) — deletion is unimplemented on
  one of the shipped backends.
- **A6 DUPLICATE.** No hashing anywhere. `grep -rn "hash\|dedup"` over the
  package returns **zero** matches outside temp-file handling. Same bytes in two
  buckets ⇒ embedded twice, paid for twice.

### B. Sync
Delta per connector via a `last_run: datetime` watermark compared client-side
against modification times — no provider change tokens, no continuation cursors.
Cursor is not persisted by this package at all; `last_run` is passed in by the
(closed-source, now dead) hosted service. `event_based` is an enum value with no
implementation. No deletion detection, no reconciliation.

### C. History
None. No document table, no versions, no location history, no tombstones.

### D. Architecture
Derived work is tied to vector rows keyed by `_file_entry_id` metadata
(`PineconeSink.py:79`), never content-addressed. Enrichment genuinely pluggable
(the factory pattern here is the cleanest of the dead packages, and the
capability-flag idea — `auto_sync_available` per connector — is worth stealing).
Providers: S3, Azure Blob, **SharePoint yes**, Supabase Storage; **Dropbox no**,
Google Drive no.

**Verdict: dead, and the most useful corpse in the review.** It got the
*interface* right (explicit `CloudFile.id`, mandatory full+delta pair,
per-connector capability flags) and then threw identity away at every call site
by assigning the path — or worse, the filename — to the id field it had
deliberately created. It is the closest architectural relative to what we are
building and it failed on exactly the axis we claim is the hard part.

---

## 5. muleline — "Universal file sync engine… SHA-256 dedup, storage backend connectors"

**S1. Real, competent, single-release solo project — but the PyPI blurb
mis-describes it.** 4,480 LOC, coherent FastAPI + SQLite (WAL, hand-rolled
versioned migrations), 6 storage backends, EXIF/thumbnail/CLIP/face pipelines.
**Zero test files** in the sdist despite a `[dev]` extra declaring pytest; one
release (2026-03-07), 19 downloads/month, GitLab-hosted. The README is honest
about what it is — "**Self-hosted file sync and photo management**… an
alternative to Immich, Nextcloud, PhotoPrism" — and the PyPI summary ("Universal
file sync engine… storage backend connectors") makes it sound like a source-
sync product. It is a **self-hosted Immich clone**.

**S2. Upload-only. This is decisive and provable from the interface.**
`StorageBackend` (`muleline/storage/base.py`) is exactly five methods:
`save / read / delete / exists / url`. **There is no `list()` and no
enumeration of any kind**, so a backend physically cannot be crawled as a
source. S3/Dropbox/GDrive/SFTP/WebDAV are **write destinations for bytes
muleline already owns**, not systems of record to sync from. The one ingest path
is `importer.import_takeout_zip()` — a one-shot Google Photos Takeout ZIP
import. "Multi-device sync" is client-pushes-manifest-of-hashes, server-replies-
what-to-transfer (`engine.py:646-653`), i.e. a sync *protocol between clients and
muleline*, not with a provider.

**Screened out on S2** — but two findings are worth keeping, because muleline is
the one package here that gets a piece of the identity problem right:

- **It decouples storage address from name.** `filename = f"{uuid.uuid4()}{ext}"`
  (`engine.py:170`) is the storage key; the human name lives separately in
  `files.original_name`. Because muleline **owns** the bytes, a rename is a pure
  metadata update and derived work is untouched by construction. It doesn't
  *solve* durable identity — it **sidesteps** it by being the system of record.
  That is the strategic alternative to our design, and worth naming as such: if
  you own the storage, you don't need this problem. Our bet is that enterprises
  won't give up their SharePoint/Dropbox.
- **A5 DELETE→RESTORE: the only pass in this review.** `delete_file` is a real
  soft delete — `UPDATE files SET deleted_at = ?` (`engine.py:440`) — with a
  matching `restore_file` clearing it (`:451`). Since derived rows key on the
  stable integer `files.id`, a delete→restore round trip **retains EXIF,
  thumbnails, CLIP and face embeddings**. Correct, and cheap, and nobody else
  here does it.

**A6 DUPLICATE — what "SHA-256 dedup" actually means:** *bytes only, and only to
skip a transfer.* `check_duplicate` runs `SELECT ... FROM files WHERE file_hash =
? AND owner_id = ?` (`engine.py:286`) before an upload is initiated and returns
`{"duplicate": True, "existing_file": ...}` (`:54-57`) — the upload never starts.
Real and useful, but note the scope: **`owner_id` is part of the predicate**, so
two users uploading the same photo store and process it twice. And derived work
is keyed on the file row, not the hash — `clip_embeddings.item_id`,
`face_embeddings`, thumbnails all reference `files(id)` (`db.py` v3–v4
migrations), never `file_hash`. **There is no content-addressed artifact
store**, so nothing is reused across documents; dedup prevents a second *copy*,
not a second *computation*.

**Verdict: component at best, not a competitor.** Different problem (own-your-
photos server), no source-side sync, no external identity. Its `deleted_at`
tombstone and its UUID-key/name-metadata split are two small pieces of evidence
that our design is the natural one *once you own the row* — the hard part we are
taking on is doing it when someone else owns the file.

---

## 6. bizon — "Extract and load your data reliably… fault-tolerant and checkpointing"

**S1. The most professionally engineered package in this review, and it does not
overclaim at all.** 12,190 LOC, **54 test files**, 46 releases, released
yesterday (2026-08-20), **5,282 downloads/month** — 5× everyone else here
combined. Two named authors, CHANGELOG, CONTRIBUTING, docker-compose, `uv.lock`,
`AGENTS.md`/`CLAUDE.md`. README says "lightweight Python **ETL framework**…
producer → queue → consumer" and that is exactly what the code is.

**S2. Wrong category — it syncs API/stream records, not files.** The 10 sources
(`bizon/connectors/sources/`) are `hubspot, notion, kafka, gsheets, gbif, cycle,
sana_ai, periscope, pokeapi, dummy` — **zero file-storage providers**, no S3, no
Dropbox, no SharePoint, no filesystem. The unit is a *record*, not a document,
and destinations are warehouses (BigQuery, file, logger). This is Airbyte-shaped
EL, not knowledge ingestion.

**Screened out on S2.** But it is the reference implementation for one thing the
brief flagged, so:

### B. Cursors and checkpointing — the best design here, and worth copying

- **Two-sided cursors, persisted relationally, not as a JSON blob.**
  `bizon/engine/backend/models.py` defines four tables: `stream_jobs`,
  **`source_cursors`**, **`destination_cursors`**, `stream_resets`. Splitting
  extract-progress from load-confirmation is the thing agentf's single
  `sync_cursor` text column cannot express.
- **The cursor carries a lifecycle, not just a position.** `CursorStatus =
  {STARTED, PULLING, PULLED, WRITTEN_IN_DESTINATION, FAILED}` — so a crash
  between "pulled from source" and "written to destination" is a *recoverable,
  named state* rather than silent data loss. `SourceCursor` also tracks
  `iteration`, `rows_fetched`, `next_pagination`, and `attempt`
  (`models.py:68-80`), and `StreamJob` holds `incremental_state` plus `attempt`.
  Compare our design: this is the argument for making the sync cursor a
  first-class row with a status machine, not a `TEXT` column.
- Sync modes are explicit and per-stream-capability: `FULL_REFRESH /
  INCREMENTAL / STREAM` (`bizon/source/config.py:10-24`), with `bizon stream
  list` flagging each stream `[Supports incremental]` / `[Full refresh only]` —
  honest capability advertising, like neumai's flags. `bizon stream reset` is an
  explicit operator-triggered reconciliation, backed by its own table.

### A/C. Identity and history — deliberately out of scope
`SourceRecord.id` is the source-native record id (`bizon/source/models.py:21`),
but on load **every row gets a brand-new `bizon_id = uuid4().hex`** with the
source id preserved only as `source_record_id`, alongside `bizon_extracted_at`
(`bizon/destination/models.py:25-28`). That is an **append-only landing log**:
no upsert, no dedup, no deletion detection, no tombstones — deduplication is left
to the warehouse (`SELECT ... QUALIFY ROW_NUMBER() OVER (PARTITION BY
source_record_id ORDER BY bizon_extracted_at DESC)` is the implied downstream
pattern). Nothing is content-hashed. There is no document, so rename/move/delete
tests do not apply.

**Verdict: component / non-overlapping, and a design reference.** Not a
competitor on any axis of our thesis. Take its checkpointing model — two-sided
cursors as rows with a status enum and an attempt counter — as the bar for ours.

---

## 7. ingestlib — "Self-hosted document intelligence for RAG… with an MCP server"

### ⚠️ The one real hit. Read this section.

**S1. Real, substantial, and the README under-claims if anything.** 13,897 LOC,
**98 test files**, 13 releases (2026-06 → 2026-07-28), 983 downloads/month, an
`evals/` harness, mkdocs site, `uv.lock`, `infra/`, 9 vector-store backends
(pgvector, Qdrant, Milvus, Weaviate, Pinecone, OpenSearch, MongoDB, sqlite-vec,
plus S3 for blobs), 4 LLM providers incl. local Ollama, real OCR (PaddleOCR +
MLX-VLM on Apple Silicon). Docstrings explain crash-ordering rationale. The MCP
server exists (`src/ingestlib/mcp/server.py`). Nothing here is overclaimed.
Only weakness: solo author, quiet ~3 weeks, 4 stars.

**S2. No external storage sync — local filesystem only.** `sync DIR` reconciles
a **local folder**: `_scan()` is `root.glob(glob)` filtered by extension
(`services/lifecycle/syncer.py:54-60`). The `storage/s3/` module is the
**artifact/blob destination**, not a source. No Dropbox, no SharePoint, no
Drive, no provider cursors, no webhooks. It sits exactly where we said: our
Layer 3, not our Layer 1–2.

It survives the screen decisively, and on identity it is the closest thing to
prior art in this entire review.

### A. Identity — mostly PASSES, and by our own mechanism

- **A1 — content-addressed durable id. `doc_id` IS the content hash.**
  `doc_id = await asyncio.to_thread(sha256_of_file, path)`
  (`services/ingest/ingestor.py:129`); `utils/__init__.py:6` documents it as
  "the content-derived document ID". Logical identity is separately
  `(namespace, source_path)` on `DocumentMeta`
  (`storage/artifacts.py:52-56`). **They deliberately separated content
  identity from location identity — the same split we are making.**
- **A2 RENAME → PASS, and they named the case.** `IngestResult.status` includes
  `"moved"` — documented as *"same checksum arrived from a new path — only the
  registry's source_path was re-pointed, nothing ran"*
  (`services/ingest/models.py:12-14`). The code is explicit, comment included:
  ```
  # THE MOVE CASE: same content, new location. The registry must
  # follow, or a later sync(old_dir, prune=True) would delete a
  # document that still exists.
  await asyncio.to_thread(artifacts.set_source_path, doc_id, path)
  status = "moved"
  ```
  (`ingestor.py:143-149`). **Zero recomputation** — no parse, no OCR, no
  classify, no split, no embed. They even anticipated the prune-deletes-a-live-
  document bug.
- **A3 MOVE → PASS.** Same code path; a move and a rename are the same event to
  a content-addressed id.
- **A4 FOLDER RENAME → PASS on cost, and this is the strongest result anywhere
  in the review.** Every file under the folder keeps its checksum, so every one
  resolves to `"moved"`: N registry pointer updates, **zero** re-derivation. The
  only cost is the re-hash of the tree (see B).
- **A5 DELETE→RESTORE → FAIL. Hard delete, no tombstone.** `aremove` is
  self-described as "The one honest delete": vectors first, then "every artifact
  under the document's prefix" (`lifecycle/remover.py:1-8`). `DocumentMeta` has
  **no `deleted_at`, no tombstone flag, no version fields at all** — the whole
  model is 10 fields (`artifacts.py:61-70`). Prune deletes outright
  (`syncer.py:88-101`). Restore = full re-ingest: OCR, classify, split, embed,
  all paid again.
- **A6 DUPLICATE → PASS, and the strongest form.** Dedup is on **file bytes**
  (sha256), and because `doc_id` *is* that hash, **every derived artifact is
  automatically shared**: parse, classify, split, chunks, vectors, manifest all
  live under `documents/{doc_id}/` (`storage/blobs.py:4`) and vector ids are
  `f"{doc_id}:{chunk_id}"`. The same PDF from two paths is parsed, OCR'd,
  classified, split, and embedded **exactly once**. Compare every other package
  here: this is real derived-work reuse across documents, not just transfer
  avoidance.

### ⛔ Where it breaks — the hole to build in

**Rename + edit in the same sync window is the unhandled case, and it is the
common one.** Replace detection is *path*-keyed: `prior =
artifacts.find_by_path(path, namespace)` (`ingestor.py:164`). So:

| Event | Path match? | Checksum match? | Outcome |
|---|---|---|---|
| edit in place | ✅ | ✗ | `replaced` — old artifacts hard-deleted after new goes live |
| rename/move only | ✗ | ✅ | `moved` — pointer re-pointed, **nothing recomputed** |
| **rename + edit** | ✗ | ✗ | **`ingested` (brand new) + old doc pruned/orphaned** |

There is no continuity spine: `replaced_doc_id` exists only in the returned
`IngestResult`, never persisted on `DocumentMeta`. **No version chain, no
location history, no `previous_doc_id`.** A document's whole past is deleted the
moment its bytes change. That is the gap our design fills: they solved *content*
identity, we need *document* identity persisting across both content and
location change — a stable spine with the content hash hanging off it, not
serving as it.

### B. Sync

Full local crawl, and **it re-hashes every byte of every file on every run**
(`_scan` then `sha256_of_file` per file, `syncer.py`). No cursor is persisted
anywhere — no delta, no mtime shortcut, no provider change tokens, no webhooks.
Deletion detection is absence-at-scan-time, guarded three ways and well
reasoned: opt-in `prune=False` default, root-scoped, `is_file()`-based rather
than scan-membership (so a narrow glob can't nuke excluded files), and an
**empty-scan refusal** so an unmounted volume doesn't wipe the corpus
(`syncer.py:16-22`). Reconciliation includes a genuine **repair phase**: two
documents claiming one `(namespace, path)` is the trace of a crashed replace,
newest `created_at` wins (`_duplicate_losers`, `syncer.py:74-84`). Phase order
is documented as load-bearing (scan → plan → execute → repair → prune).

### C. History

**None.** No versions, no location history, no tombstones. See A5 and the gap
above. This is the single biggest divergence from our design.

### D. Architecture

**Derived work is cached by content hash — the thing nobody else here does.**
"Artifacts are the source of truth; the vector store is an index over them"
(`lifecycle/backfiller.py:1-10`), so `backfill()` re-embeds from stored
parse/classify/split artifacts — swapping embedding models costs *embedding
time, not pipeline time*, and needs no OCR server. That is exactly the property
we want. Blob layout is `documents/{doc_id}/...` so a corpus moves between
backends unchanged (`storage/blobs.py:4`). Enrichment is pluggable per stage
(parse/classify/split/extract, provider-swappable LLM+OCR). Connector interface
cost: no source connectors exist, so unknown — but the `VectorStore` abstraction
is clean across 9 backends. Providers: **none** (Dropbox no, SharePoint no).

**Verdict: component, and a strong one — the closest prior art on identity, but
not a competitor.** It independently arrived at content-hash-as-document-id and
at content-hash-keyed derived-work caching, and it passes rename, move,
folder-rename, and duplicate. It has **no external storage connectors, no sync
cursor, no tombstones, no version or location history**, and it breaks on
rename+edit. This is the package to take seriously: it validates our identity
mechanism (which is reassuring *and* means we cannot claim it as novel) while
leaving the whole Layer 1–2 problem — durable identity across *provider* change,
with history — untouched. Realistically a **build-on / integrate** candidate for
Layer 3, not a threat.

---

## 8. infona-client — "Infona living context graph (OSS core)"

**S1. Large, real, actively developed — but it is an open-core slice of a
different product.** 148,315 LOC across 26 subsystems (graph, resolver,
enrichment, verification, spatiotemporal, qc, research, skills, telemetry…),
Neo4j + pgvector + rdflib + Anthropic SDK, released **today** (2026-08-21),
288 downloads in the last week (essentially all of its 288/month — a brand-new
package). "OSS core" is doing real work in that blurb: `docs/BOUNDARY.md` is
linked as "what's free", the product itself is a waitlist/demo at infona.ai, and
an `entitlement.py` sits in `graph/`. Zero test files ship in the sdist (the
repo has CI; tests are simply excluded from the distribution).

**Caveat on the LOC number:** some of that mass is unwired scaffolding, and to
their credit they say so in the code. `pipeline/envelope.py` — the "universal
per-artifact metadata every pipeline stage carries" — states plainly:
*"**This is a schema/type stub only.** Nothing in `infona_client` constructs or
consumes an `ArtifactEnvelope` yet — no pipeline stage … is wired to populate or
read it."* Honest, but 148k LOC should not be read as 148k LOC of working
pipeline.

**S2. No — and it is a category away.** No storage providers at all
(`grep` for dropbox/sharepoint/gdrive finds only config strings and unrelated
`s3` mentions). Inputs are **CSVs and API/web sources** (`web_sources/`,
`enrichment/sources/`). The README's own framing: "Turn CSVs into a context
graph."

**Screened out — different problem, and worth stating precisely why.** Infona
solves **entity identity**, not **file identity**: two sources disagree about
Acme's headquarters, so it dedupes name variants onto one supplier, records
provenance (`erp, 2026-03-01, source_of_truth`), resolves the conflict by
authority, keeps the losing citation queryable, and stamps last-verified. Its
unit is a *fact* (`derive_fact_id`, `graph/assertion_model.py`,
`graph/history.py`, `kg_writer_delta.py` as a "replay-stable receipt of a
write"). There are no documents, no files, no paths — so rename/move/delete
tests are undefined here.

Two ideas worth borrowing, since they solved the analogous problem one layer up:
its per-assertion **provenance + conflict resolution with the loser retained and
queryable** is the shape our version history should have (we keep superseded
derived work addressable, we don't just overwrite), and **fail-closed** behaviour
— the README publishes its own eval misses and calls three of them "the product
failing closed instead of returning a silent wrong total" — is the right posture
for a reconcile that can't prove a deletion.

**Verdict: not a competitor. Adjacent layer (entity/fact graph above documents),
plausible downstream consumer.**

---

# G1. Summary table

| Package | Real project? | Syncs external storage? | Durable identity? | Rename cost | Verdict |
|---|---|---|---|---|---|
| **ingestlib** | **Yes — strong** (13.9k LOC, 98 test files, 13 releases) | No — local folder only | **Yes — `doc_id` = sha256 of content** | **Zero** — status `"moved"`, registry re-points, nothing recomputed | **Component** (build-on candidate; closest prior art) |
| **kbforge** | **Yes — strong** (3.7k LOC, 25 test files, shipped today) | No — local fixture + `git log` only | No — `doc_id` = path; `content_hash` even *includes* the path | Full re-synthesis **+ old concept stranded** (duplicate) | Adjacent (KB producer/publisher) |
| **bizon** | **Yes — strongest engineering** (12.2k LOC, 54 test files, 46 releases, 5.3k dl/mo) | Records/APIs, not files | N/A — append-only log, new `uuid4` per row | N/A (no documents) | Component / design reference (cursors) |
| **muleline** | Yes, competent, 0 tests, 1 release | **No — upload-only** (`StorageBackend` has no `list()`) | Sidesteps it — owns storage, UUID key + name as metadata | Zero (metadata only) — but it owns the file | Component (different product: Immich clone) |
| **infona-client** | Yes, large, partly unwired stubs | No — CSVs / web / APIs | Entity identity, not file identity | N/A | Adjacent (fact graph above us) |
| **agentf** | Barely — 6.8k LOC, **0 tests**, 1 star, abandoned 4mo | Yes, but full listing + client-side mtime filter | **No** — `sha256(path)[:16]`; no content hash anywhere | Re-embed everything **+ orphan forever** (no deletion detection) | **Vapor-adjacent** / not a competitor |
| **neumai** | Was real (867 stars) — **dead 2.5yr, neum.ai is 404** | Yes — full+delta ABC, 8 sources | No — `id = obj.key`; SharePoint uses the **bare filename** | Re-embed all chunks (chunk ids embed the path) + orphans | Dead — cautionary tale |
| **mnemosyne-connectors** | **No — empty wheel, zero modules** | Unassessable | Unassessable | Unassessable | **Vapor** |

# G2. Is any a genuine near-duplicate of our design?

**No — but one is much closer than expected, and it changes what we can claim.**

**`ingestlib` independently arrived at our core identity mechanism.** `doc_id` is
the sha256 of file content; logical identity is separately `(namespace,
source_path)`; a rename or move is detected as `"moved"` and costs a single
registry pointer update with **zero** re-derivation; identical bytes are parsed,
OCR'd, classified, split, and embedded exactly once; and derived artifacts are
content-hash-addressed under `documents/{doc_id}/` so re-embedding into a new
vector store reuses all upstream work. That is A2, A3, A4, and A6 passing, by our
own mechanism, in a package with 98 test files. **We cannot present
content-addressed document identity plus content-keyed artifact caching as
novel.** If anyone does the search we just did, they will find it.

What is still unclaimed, after reading all eight:

1. **Nobody syncs from an external storage provider with durable identity.**
   ingestlib is local-folder-only with no cursor and re-hashes the whole tree
   every run; the two packages that *do* touch SharePoint/Drive/S3 (agentf,
   neumai) both assign the path — or the bare filename — to the id field.
2. **Nobody has tombstones on documents.** Only muleline has `deleted_at`, and
   only because it owns the bytes. ingestlib hard-deletes ("the one honest
   delete"), kbforge unlinks the mirror slot, agentf and neumai never notice a
   delete at all. **Delete→restore costs a full recompute everywhere except
   muleline.** 0 for 7 on the packages that sync anything.
3. **Nobody has a document spine that survives both content *and* location
   change.** ingestlib's `replaced_doc_id` is returned and then discarded, never
   persisted; there is no `previous_doc_id`, no version chain, no location
   history. Its unhandled case — **rename + edit in the same window** → new
   document, old one pruned, everything recomputed — is the exact seam our
   design closes, and it is the common real-world event.
4. **Nobody combines a real sync cursor with real identity.** bizon has the best
   cursor design here (two-sided cursors as rows with a status machine) and no
   documents; ingestlib has the best identity and no cursor at all. **Nobody has
   both.** That intersection is our position, and it is empty.

# G3. Explicit overclaims

- **`mnemosyne-connectors` — the worst, and outright false.** The blurb sells
  five named connectors, incremental sync, content deduplication, and per-source
  chunking. The **wheel contains zero Python modules**; `top_level.txt` is
  empty; the sdist's only `.py` file is a test importing a module that isn't
  there. The repo URL 404s and both declared domains don't resolve. Nothing
  behind the sentence.
- **`agentf` — "27 data source connectors" is inflated and shallow.** 25 modules,
  26 enum values, claimed as 27 in four places. Twelve are SQL/OLAP row-dumpers
  (tidb/oceanbase/doris are ~50-line shells delegating to one shared
  `SQLConnector`), and the two enterprise file providers that matter —
  SharePoint and Google Drive — do **single-level, non-recursive listings**, so a
  site with subfolders is mostly invisible. Zero tests, abandoned since April.
- **`muleline` — the PyPI summary mis-sells the product.** "Universal file sync
  engine… storage backend connectors" reads as source-side sync; the code is a
  self-hosted photo/file server whose `StorageBackend` has **no `list()` method**
  and therefore cannot ingest from any of the six "connectors" it advertises —
  they are write destinations. Its README is honest (it says Immich/Nextcloud
  alternative); the PyPI blurb is not. Its "SHA-256 deduplication" is real but
  narrower than it sounds: **bytes only, scoped per `owner_id`, and only to skip
  a transfer** — no derived work is shared, since embeddings key on the file row.
- **`neumai` — stale rather than dishonest**, but PyPI still presents an active
  product ("Package containing connectors for Neum AI", homepage
  `https://neum.ai`) when the domain **returns 404** and the last commit was
  January 2024.
- **Not overclaiming, and worth saying so:** `bizon`, `kbforge`, and `ingestlib`
  all describe themselves accurately. kbforge volunteers its own defects in code
  comments ("a removed file leaves a stale concept"), infona labels its own
  unwired stub a stub, and ingestlib under-claims if anything.
