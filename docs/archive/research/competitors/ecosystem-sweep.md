# Ecosystem sweep: who has already built this?

Search date: 2026-08-21. Written incrementally as the sweep ran.

**What we are looking for.** Anything that already does the four things our
design does together: (1) read-only connectors to Dropbox / SharePoint /
Nextcloud-WebDAV / SFTP / S3, (2) a durable per-document identity independent of
path and filename, (3) incremental change detection with per-provider cursors
covering renames, moves, edits, deletes and restores, (4) derived AI artifacts
cached by content hash so a rename is free and a duplicate is processed once.

Finding prior art is the *goal*, not the risk.

Scoring shorthand used throughout:

| Column | Meaning |
|---|---|
| **ID** | durable identity across rename/move — yes / partial / no / unknown |
| **CUR** | incremental sync from external providers with cursors |
| **CAS** | caches derived work keyed by content hash |

`partial` is used strictly: it means the mechanism exists but is defeated by
some common case (e.g. identity survives rename but not a move across a share
boundary; or dedup exists for storage but not for derived work).

---

## Angle 2 — GitHub (topics + code search)

### Onyx (ex-Danswer) — the closest product-level competitor

`onyx-dot-app/onyx` · Python · MIT-ish (NOASSERTION, EE dirs are source-available) ·
31.7k stars · pushed 2026-08-21.

Open-source Glean: ~50 connectors (Dropbox, SharePoint, Google Drive, Confluence,
Slack, S3/blob, Egnyte…), chunking, embedding, hybrid search in Vespa, chat.
This is the single most threatening thing in the sweep — and it is structurally
different from us in all four places we care about. Evidence, read from source:

**Identity — partial.** `Document.id` is a plain string the *connector* invents.
Dropbox: `id=f"doc:{entry.id}"`; SharePoint: `id=driveitem.id`. So where a
provider issues a stable id, identity does survive rename and move — for free,
because it is the provider's id, not Onyx's. The consequences of *not* minting
your own id are visible: `NormalizationResult.candidate_document_ids` exists
because "a single URL may map to multiple canonical `Document.id` values", and
there is a migration literally named
`reset_userfile_document_id_migrated_.py`. For a provider with no stable id
(WebDAV, SFTP, plain S3, the web connector) the id is path/URL-derived, so a
rename is a delete plus a create. There is no platform-issued id, no location
history table, no version table, and no tombstone: `db/models.py::Document` is
keyed `id: primary_key=True` with `doc_updated_at`, `last_modified`,
`last_synced` — deletion removes the row and the Vespa doc.

**Cursors — partial, per connector, wildly uneven.** The interface offers three
shapes: `LoadConnector.load_from_state()` (full pull), `PollConnector.poll_source(start, end)`
(time window), and `CheckpointedConnector` with a typed `ConnectorCheckpoint`.
SharePoint is genuinely cursor-based and good — `SharepointConnectorCheckpoint`
carries `current_drive_delta_next_link` and resumes the Graph `/root/delta`
endpoint with a stored `token`, with an explicit note that the delta API can
return the same item on multiple pages. Dropbox, by contrast, is
`LoadConnector, PollConnector` only: `files_list_folder_continue(result.cursor)`
is used for *pagination inside one full listing*, not as a persisted delta
cursor between syncs. So Dropbox is a full re-enumeration filtered by mtime.
There is no uniform capability declaration reconciling this; the asymmetry
leaks into each connector's shape.

**Content-hash cache — no.** `content_hash` exists twice and neither is an
artifact cache. On `DocumentBase` it is an MD5 of title + section text +
metadata + owners, documented as *"a fallback dedup gate for connectors that
don't supply `doc_updated_at`"*. On the `document` table it is *"MD5 hash of
title + section text at last successful index. Used to skip re-indexing when
content hasn't changed."* Both are change gates keyed **to a document id**, not
cache keys. Two identical files in two folders are chunked, embedded and
summarized twice. Notably the docstring says image summarization is excluded
because it is "non-deterministic" — i.e. Onyx does not treat derived work as a
pure function of content, which is exactly our P4.

**Verdict: competitor** (product), **not** prior art for the design. Onyx has
the connector breadth we want and none of the identity/CAS substrate. It is the
best available evidence that the substrate is the unbuilt part.

### elastic/connectors — the closest thing to our *connector contract*

`elastic/connectors` · Python · Elastic License 2.0 (NOASSERTION) · 133 stars ·
pushed 2026-08-21. ~30 sources incl. `dropbox`, `sharepoint/sharepoint_online`,
`sharepoint/sharepoint_server`, `onedrive`, `s3`, `network_drive`,
`google_drive`, `box`, `azure_blob_storage`, `directory`.

Low stars, high relevance: this is a maintained, production connector SDK whose
interface is almost exactly our Layer 1, and it is the strongest evidence that
our connector contract is a known-correct shape rather than an invention.

**Cursors — yes, and with a capability flag.** `libs/connectors_sdk/source.py`
declares a class-level `incremental_sync_enabled = False` that surfaces in the
connector's advertised features (`"incremental_sync": {"enabled": ...}`) — a
*declared capability*, exactly our `Capabilities.change_feed`. Sources
implement `get_docs(filtering=None)` (full) and
`get_docs_incrementally(sync_cursor, filtering=None)` — *"Returns an iterator on
all documents changed since the sync_cursor"*, yielding
`(doc, download_coro, operation)` where operation is index / update / **delete**.
`self._sync_cursor` is a persisted dict. Crucially there is a documented
fallback for sources with no real change feed: `CURSOR_SYNC_TIMESTAMP =
"cursor_timestamp"` with `update_sync_timestamp_cursor(timestamp)` — i.e. a
timestamp masquerading as a cursor, which is the same degradation our tier-2/3
handling describes. SharePoint Online is a real delta cursor:
`DELTA_LINK_KEY = "@odata.deltaLink"`, `scroll_delta_url`, `drive_items_delta`,
`DriveItemsPage(items, delta_link)`.

**Identity — partial, and for the same reason as Onyx.** `_id` is the provider's
id (`"_id": response.get("id")`). `DataSource.hash_id(_id)` exists but is
explicitly only *"a hash function on a document `_id`, which returns a hashed
`_id` with a length below the elasticsearch `_id` size limit"* — a length fix,
not identity. Identity is therefore inherited from the provider, undefined
where the provider has none, and not portable across providers.

**Content-hash cache — no.** `download_and_extract_file` /
`download_to_temp_file` extract inline per document per sync. Nothing is keyed
by content hash; deletion is index-diff, not a tombstone; there is no version
or location history at all.

**Verdict: component (design reference, and possibly a vendored source of
provider quirks).** Its `get_docs_incrementally` + `incremental_sync_enabled`
pair independently validates our `list_changes(cursor)` + declared-capability
design. Licence (Elastic 2.0) makes actually depending on it awkward.

### Other RAG / enterprise-search platforms (same shape, briefer)

| Project | Lang | Lic | Stars | ID | CUR | CAS | Verdict |
|---|---|---|---|---|---|---|---|
| [xynehq/xyne](https://github.com/xynehq/xyne) — OSS Glean alternative | TS | Apache-2.0 | 679 | partial (provider id) | partial | no (no `content_hash` anywhere in repo) | competitor (product) |
| [codelibs/fess](https://github.com/codelibs/fess) — self-hosted enterprise search on OpenSearch, crawls web/file/DB | Java | Apache-2.0 | 1.1k | no (URL-keyed) | partial (crawl scheduling) | no | competitor (product) |
| [infinilabs/coco-server](https://github.com/infinilabs/coco-server) — AI enterprise search, connector-based | TS/Go | NOASSERTION | 145 | unknown | partial | unknown | competitor (product) |
| [Tencent/WeKnora](https://github.com/Tencent/WeKnora) — LLM doc-understanding + RAG framework | Go | NOASSERTION | 20.3k | see below | see below | see below | competitor — investigated |
| [GerevAI/gerev](https://github.com/GerevAI/gerev) — AI enterprise search | Python | MIT | 2.8k | no | no | no | irrelevant (dead, 2023) |
| [OcularEngineering/ocular](https://github.com/OcularEngineering/ocular) | TS | NOASSERTION | 444 | unknown | partial | no | irrelevant (dead, 2024) |
| [ctxd-dev/ctxd](https://github.com/ctxd-dev/ctxd) — "connects your cloud data, searchable by agents" | Python | none | 75 | unknown | unknown | unknown | too immature |
| [joungminsung/OpenDocuments](https://github.com/joungminsung/OpenDocuments) — self-hosted RAG over GitHub/Notion/Drive/local | TS | MIT | 106 | unknown | partial | no | too immature |
| [openviglet/turing-ce](https://github.com/openviglet/turing-ce) — OSS enterprise search + genAI | Java | Apache-2.0 | 18 | no | partial | no | irrelevant |
| [cohere-ai/quick-start-connectors](https://github.com/cohere-ai/quick-start-connectors) | Python | MIT | 154 | no (stateless proxies) | no | no | irrelevant (dead, 2024) |

The pattern across all ten is identical and worth stating once: **connector
breadth is a solved, commodity problem and the identity substrate is absent
everywhere.** Every one of them treats a document as "whatever the provider's
id says it is", re-extracts on every content change, and expresses deletion as
absence from a full listing.

### Tencent/WeKnora — the nearest miss in the RAG space

Go · NOASSERTION · 20.3k stars · pushed 2026-08-21. LLM document-understanding +
RAG framework with a real data-source connector layer.

This one deserves detail because two of its four ideas are ours.

**Cursors — yes, and the design is close to ours.** The connector interface is
five methods:

```go
type Connector interface {
    Type() string
    Validate(ctx, *DataSourceConfig) error
    ListResources(ctx, *DataSourceConfig) ([]Resource, error)
    FetchAll(ctx, *DataSourceConfig, resourceIDs []string) ([]FetchedItem, error)
    FetchIncremental(ctx, *DataSourceConfig, cursor *SyncCursor) ([]FetchedItem, *SyncCursor, error)
}
```

with `SyncCursor{ LastSyncTime *time.Time; ConnectorCursor map[string]any; LastSchemaHash string }`
— an opaque per-connector cursor **plus** a timestamp fallback, the same
two-tier degradation our capability axes encode. Persisted as
`data_sources.last_sync_cursor TEXT`, alongside `sync_mode`,
`conflict_strategy` and `sync_deletions` flags. Deletions are derived by set
difference against the cursor's prior contents.

**Identity — partial, but with one idea worth stealing.** Documents
(`knowledges`) are matched on `FetchedItem.ExternalID`, the provider's id — same
ceiling as Onyx. But the **`resources`** table is a genuine
durable-handle-over-mutable-location model:

```sql
handle VARCHAR(22) NOT NULL UNIQUE,   -- durable, platform-issued
provider VARCHAR(32) NOT NULL,
physical_path TEXT NOT NULL,          -- mutable
location_hash VARCHAR(64) NOT NULL,
content_hash VARCHAR(64) NOT NULL,
state VARCHAR(16) DEFAULT 'active',
deleted_at DATETIME
```

`handle` is platform-minted and independent of `physical_path`, and
`location_hash` is deliberately separated from `content_hash` — which is exactly
our P1 + P3 split. Soft `deleted_at` on every table is a tombstone in effect,
and `chunk_revisions` / `content_revision` / `wiki_page_revisions` give real
version history.

**Content-hash cache — no.** The schema has **no** table containing embedding,
cache, or artifact. Derived work hangs off `knowledges.id` (`embedding_model_id`,
`summary_status`, `chunks.knowledge_id`), not off `content_hash`. So the hashes
are change gates and storage dedup, not artifact cache keys. And there is no
location *history* — `knowledges` carries a single flat `file_path` + `file_hash`.

**Verdict: competitor, and the nearest miss found in the RAG ecosystem.** It has
our cursor model and half our identity model, applied to storage blobs rather
than to documents, and it does not close the loop to derived-artifact caching.

---

## Angle 4 — Other language ecosystems

This is where the real prior art lives. Four of these solved one of our four
problems properly, decades ago, and none solved all four.

### Apache ManifoldCF (Java) — the historical ancestor of our connector layer

[apache/manifoldcf](https://github.com/apache/manifoldcf) · Java · Apache-2.0 ·
86 stars · last push 2026-08-06 (alive but quiet; ~2.29 releases).
Framework of "repository connectors" (SharePoint, Documentum, FileNet, Alfresco,
CIFS, WebDAV, JDBC…) feeding output connectors (Solr, ES).

Two of its concepts are ours under different names.

**Declared change-feed capability — this is our `Capabilities.change_feed`, as
an enum.** Connectors declare a *model*, and `MODEL_ADD_CHANGE_DELETE` means
*"the `addSeedDocuments()` method supplies at least those matching documents
that have been added, changed, or removed in the repository, within the
specified time interval"* — with weaker models (`MODEL_ALL`, `MODEL_ADD`,
`MODEL_ADD_CHANGE`) for repositories that cannot. That is the same tiering
idea our capability axes encode, shipped in 2010.

**Version string — a precursor to our artifact cache key, keyed the wrong way.**
The docs: *"The document version string is used by ManifoldCF to determine
whether or not the document or configuration changed in such a way as to require
that the document be reprocessed"*, and the connector writer must *"include
everything in the version string that could potentially affect how the document
gets processed. That may include the version of the document in the repository,
bits of configuration information, metadata, and even access tokens."* Compare
our artifact key: `content_hash + processor + version + config`. Same insight —
except ManifoldCF stores the version string **against the document identifier**.

**Identity — no.** A document identifier is *"an arbitrary identifier, whose
meaning determined only within the context of a specific repository connector,
which the connector uses to describe a document within a repository"*, and the
connector writer picks the format — in practice a path or URL. Rename the file
and the identifier changes: new document, full reprocess, and the old one is
reaped as missing. There is no content addressing anywhere, so a duplicate is
crawled and extracted twice.

**Verdict: component (design ancestor).** Worth reading before finalising our
capability declaration; not adoptable (Java, dormant community, no CAS).

### rclone (Go) — the analogous provider abstraction, deliberately stateless

[rclone/rclone](https://github.com/rclone/rclone) · Go · MIT · 59.3k stars ·
pushed 2026-08-21. ~70 storage backends behind one `fs` interface — structurally
our Layer 1, with vastly more provider coverage.

Its rename handling is the single most useful negative result in the sweep,
because rclone chose the opposite of our design *on purpose*:

> "By default, rclone doesn't keep track of renamed files, so if you rename a
> file locally then sync it to a remote, rclone will delete the old file on the
> remote and upload a new copy."

`--track-renames` recovers renames **heuristically and per-run**: it collects
objects present in destination-only and source-only, then pairs them with
`--track-renames-strategy` (default `hash`; also `modtime`, `leaf`, `size`) — and
the docs state flatly: **"`--track-renames` is stateless like all of rclone's
syncs."** Requires server-side move/copy support and a compatible hash on both
ends, is incompatible with `--no-traverse`, and "uses extra memory to keep track
of all the rename candidates".

- **ID: no** — stateless by design; identity is reconstructed each run or not at all.
- **CUR: no** — full traversal each side; `rclone bisync` keeps listing files but that is a diff cache, not a provider cursor.
- **CAS: no** for derived work.

**Verdict: component.** The `fs` backend interface is the best available
reference for the shape of a provider abstraction, and rclone is a plausible
*implementation* of hard-to-reach providers (there is a Python-usable
`rclone rcd` HTTP API). It is emphatically not a competitor: it proved that
without durable state, rename detection is a per-run heuristic — which is the
exact gap our registry fills.

### Nextcloud server (PHP) — durable file identity, in production, for 15 years

[nextcloud/server](https://github.com/nextcloud/server) · PHP · AGPL-3.0 · ~30k.

**ID: yes — and the mechanism is precisely ours.** Read from
`lib/private/Files/Cache/Cache.php::moveFromCache`: a move issues

```sql
UPDATE filecache SET path = ?, path_hash = md5(?), name = ?, parent = ?
WHERE fileid = ?
```

The `fileid` is **never** written. For a directory move it rewrites every
descendant's path with a SQL `CONCAT(target, SUBSTRING(path, len+1))` batched
over `getChildIds()`, again filtered `WHERE fileid IN (...)` — so **every
descendant keeps its identity across a subtree move**. That is our folder
identity + subtree operation, in SQL, at scale. Note also `path_hash` kept
separate from content: the same location-hash / content-hash split WeKnora made.
Exposed to clients as the `oc:fileid` WebDAV property, which is why Nextcloud is
one of the providers where our identity resolution can be exact.

- **CUR: partial** — no delta cursor in WebDAV; Nextcloud has no change feed we
  can consume (our own architecture doc already notes this: "identity is exact,
  change detection costs a read").
- **CAS: no** — previews/thumbnails are keyed by `fileid`, not content hash, so a
  duplicated file regenerates them.

**Verdict: component / provider.** Not a competitor: it is one end of our
connector. But its `filecache` schema is the best real-world validation that a
platform-issued integer id plus a mutable path column is the right shape.

### Perkeep (Go) — the purest content-addressed identity model

[perkeep/perkeep](https://github.com/perkeep/perkeep) · Go · Apache-2.0 · 7.2k
stars · **last push 2026-02-01** (effectively dormant).

Perkeep separates immutable content from mutable identity more cleanly than
anything else found. Blobs are content-addressed. A **permanode** is *"an anchor
from which you build mutable objects… really just a signed random number"*, and
*"a permanent reference to a mutable object then is simply the blobref of the
permanode."* Mutation happens through **claims**: *"schema blobs which reference
a permanode and say things like 'set the field foo to value bar'"*, and *"the
state of a permanode is the result of combining all attribute-modifying claims
which reference it, in order."*

Map onto us: permanode = our `document_id`; claims = our append-only location and
version history; blobs = our `content_objects`. Perkeep is, at the data-model
level, a **genuine near-relative of our core** — and it is the strongest
independent confirmation that "mint a meaningless durable anchor, attach
everything else as ordered facts about it" is the correct shape.

- **ID: yes** (by construction). **CUR: no** — it is a store you push into, with
  no provider connectors or cursors. **CAS: partial** — content is addressed, but
  there is no derived-artifact-by-hash cache for AI work.

**Verdict: component (design reference, strongly recommended reading), not a
competitor.** Dormant, Go, and it has no connector layer at all.

### Backup / dedup systems — "a rename costs nothing" is only half true

restic ([restic/restic](https://github.com/restic/restic), Go, BSD-2, 35.6k, 2026-08-01),
BorgBackup, and [kopia/kopia](https://github.com/kopia/kopia) (Go, Apache-2.0,
13.9k, 2026-08-18) all use chunk-level content-addressed storage, so **renaming
does not re-upload bytes** — the chunks hash the same and the new tree entry just
points at them.

But the nuance matters for us, and it cuts against a loose reading of our own
claim. restic's incremental scan is **path-keyed**: the docs say a file is
presumed unchanged only when it is *"at the same location as in a previous
backup"* and its mtime, ctime and inode all match. Rename a file and it misses
the parent-snapshot check, so it is fully re-read and re-chunked locally — free
in bandwidth, not free in work. And none of the three records that a rename
*happened*: a snapshot is a tree of paths pointing at content hashes, with no
per-file identity carried between snapshots. You cannot ask restic "where has
this file lived?"

- **ID: no.** **CUR: no** (local filesystem scan). **CAS: yes**, for storage only.

**Verdict: component (mechanism reference).** The precise lesson: content
addressing makes a rename cheap; only a durable identity makes a rename
*legible*. We are claiming both, and should keep saying so separately.

### Others in this angle, briefer

| Project | Lang | Lic | Stars | ID | CUR | CAS | Verdict |
|---|---|---|---|---|---|---|---|
| [syncthing](https://github.com/syncthing/syncthing) — P2P file sync, block-level hashing, per-device version vectors, file versioning | Go | MPL-2.0 | ~70k | partial (version vectors keyed by path; rename = delete+create in older versions) | yes (index exchange + local version counters) | yes (block map), storage only | component |
| **[spacedriveapp/spacedrive](https://github.com/spacedriveapp/spacedrive)** — see the dedicated section below | Rust | NOASSERTION | 38.8k | **yes** | no | **yes** | **near-duplicate of our registry** |
| [seafile](https://github.com/haiwen/seafile) — file sync/share with git-like content-addressed object store + "file properties" | C | AGPL-ish | 15.2k | partial (git-like commits; identity is path-in-commit) | yes (own protocol) | storage only | irrelevant to us |
| [owncloud/ocis](https://github.com/owncloud/ocis) — ownCloud Infinite Scale; storage-provider abstraction (CS3 API) with opaque resource ids | Go | Apache-2.0 | 2.1k | yes (CS3 `ResourceId{storage_id, space_id, opaque_id}`) | partial | no | component (its CS3 resource-id model is worth reading) |
| [quickwit](https://github.com/quickwit-oss/quickwit) — search engine | Rust | AGPL-3.0 | ~10k | n/a | n/a | n/a | component (index tier only) |
| [apache/nutch](https://github.com/apache/nutch) — web crawler; CrawlDb, adaptive fetch scheduling, `MD5Signature`/`TextProfileSignature` dedup | Java | Apache-2.0 | ~3k | no (URL-keyed) | partial (CrawlDb per-URL fetch schedule) | partial (signature dedup at index time only) | component (its adaptive re-fetch scheduling is directly reusable for tier-3 providers) |
| [ninthhousestudios/smriti](https://github.com/ninthhousestudios/smriti) — "content-addressed filesystem indexer — tracks files by BLAKE3 hash, detects moves/copies/edits" | Rust | AGPL-3.0 | 0 stars, pushed 2026-08-09 | yes (by description) | no (local FS only) | unknown | irrelevant (one-person, unproven) — but note the *description* is our elevator pitch for local files, which says the idea is in the air |

### Spacedrive — the genuine near-duplicate of our registry

[spacedriveapp/spacedrive](https://github.com/spacedriveapp/spacedrive) · Rust ·
NOASSERTION (AGPL-family) · 38.8k stars · pushed 2026-07-29 (v1 in maintenance,
v2 a rewrite in progress). "Cross-platform file explorer powered by a virtual
distributed filesystem."

**Stop and read this one.** Its v2 data model
([v2.spacedrive.com/core/data-model](https://v2.spacedrive.com/core/data-model))
is our registry with different nouns:

| Spacedrive | Ours |
|---|---|
| `Entry{ id, uuid (global identifier), name, kind, parent_id, content_id, volume_id, size }` | `documents` + `locations` (path via `parent_id`, so a rename is `UPDATE name`) |
| `ContentIdentity{ uuid, content_hash (fast sampling), integrity_hash (full validation), mime_type_id, entry_count }` | `content_objects` (with a duplicate counter) |
| `Sidecar` → links to `ContentIdentity` | `derived_artifacts` keyed by `content_hash` |
| `UserMetadata{ entry_uuid OR content_identity_uuid }` | our P3 split, made explicit in a schema |

Two details deserve quoting because they are our design statements, independently
arrived at:

> "Sidecars link to ContentIdentity, not Entry. This means one thumbnail serves
> all duplicate files."

That is P4 — derived work is a pure function of content — implemented. And
`UserMetadata` being scoped to *either* `entry_uuid` *or* `content_identity_uuid`
is P3 — "the object changed" versus "the bytes changed" — modelled as a schema
constraint rather than left to convention. It also separates a cheap
`content_hash` (sampled) from an expensive `integrity_hash` (full), which is a
refinement we do not currently have.

**What it does not have, and this is the whole difference:**
- **CUR: no.** Identity comes from *local* indexing of mounted `Volume`s and
  `Location`s with filesystem watchers. There are no read-only connectors to
  Dropbox / SharePoint / WebDAV / SFTP / S3, no per-provider delta cursors, and
  no capability model for providers that lack a change feed. Our entire Layer 1
  and identity-membrane problem — the part that is actually hard — is out of
  scope for them.
- **No tombstones, no version history, no location history.** The docs mention
  neither. `Entry` holds one current name and parent; there is no record of
  where a file used to live or what it used to contain.
- **No AI processing DAG.** Sidecars are thumbnails and metadata, not extracted
  text, summaries, embeddings or TOC trees, and there is no processor/version/
  config dimension in the cache key.
- **Different product.** A local-first desktop file explorer, not a self-hosted
  server with a REST/MCP surface.

**Verdict: near-duplicate of Layers 2–3, zero overlap on Layer 1.** The right
response is not alarm but theft: their `content_hash`/`integrity_hash` split and
their `entry_count` on content identity are both improvements we should copy, and
the fact that an independent 38k-star project converged on the same three-table
split is the strongest possible evidence the shape is right.

---

## Angle 5 — Adjacent framings (the angle that paid off most)

### 5a. Data catalog / lineage tools — the flagged hypothesis is **false**

The brief asked whether DataHub / OpenMetadata have already solved "durable
entity identity across changing physical location", since that is their core
problem for tables, and whether their URN model is worth copying for files.

**Answer: no, and their model is the one we deliberately rejected.** This is a
useful, load-bearing negative result.

**DataHub** ([datahub-project/datahub](https://github.com/datahub-project/datahub),
Java/Python, Apache-2.0, 12.6k stars, active). A dataset URN is
`urn:li:dataset:(urn:li:dataPlatform:kafka,PageViewEvent,PROD)` — the triple
(platform, **name**, fabric). The URN is immutable *as a string*, but it is
**derived from the name**, so the identity is the location. Their own docs say
what happens on a rename, and it is exactly our failure mode:

> "…that table's dataset URN changes (for example ….ORDERS becomes ….Orders) and
> the previously ingested entity is orphaned; soft-delete the old one or
> re-ingest with stateful ingestion so it is cleaned up."

A rename produces a *new entity* and orphans the old one, with broken lineage as
the documented consequence. So DataHub's URN is a deterministic global
*address*, not a durable identity — the opposite of our `document_id`. **Do not
copy the URN model.** If anything this is corroboration: the biggest catalog in
the world has our problem and has not solved it, which is a point in favour of
minting an opaque id.

**What DataHub *does* have that is worth copying: stateful ingestion.** It is a
clean, generic solution to our tier-3 deletion problem. A
`DatahubIngestionCheckpoint` (with `IngestionCheckpointState`, up to 16 MB) is
persisted per pipeline name between runs, and stale-entity removal
*"soft-deletes the tables and views that were found in the last successful run
but missing in the current run"*. Plus "redundant run elimination" — skipping a
re-run for a time window already covered. That is cursor + set-difference +
tombstone as a reusable framework component, and it is the design we should
mirror for scan-based (no change feed) providers.

**OpenMetadata** ([open-metadata/OpenMetadata](https://github.com/open-metadata/OpenMetadata),
Java/Python, Apache-2.0, 14.9k stars, active). Better than DataHub on paper:
every entity has both a UUID `id` **and** a `fullyQualifiedName` of the form
`serviceName.databaseName.tableName`. So a stable opaque id does exist. But the
FQN is the addressing key used throughout the API and by ingestion matching, so
in practice a rename still means a new FQN with cascade handling, and the UUID
does not by itself rescue identity. **ID: partial. CUR: partial** (its
ingestion framework has per-source incremental support). **CAS: no.**

**Amundsen** — table-key-based (`db://cluster.schema/table`), same
name-derived-address model, less active. Irrelevant.

**Net verdict for 5a: not competitors, not prior art for identity. One genuinely
reusable pattern (stateful ingestion).**

### 5b. ECM / JCR / CMIS — **the category is not unnamed. It is called ECM, and CMIS standardised most of our contract in 2010.**

This is the single most important finding in the sweep, and it reframes the
project: three of our four pillars are an OASIS standard, and we have been
inventing vocabulary for things that already have specification names.

**CMIS (OASIS Content Management Interoperability Services, v1.0 2010, v1.1
2013).** Read the identity language against our P1:

> "Every CMIS object has an opaque and immutable Object Identity (ID), which is
> assigned by the repository when the object is created. An ID uniquely
> identifies an object within a repository regardless of the type of the object.
> Repositories SHOULD assign IDs that are 'permanent' — that is, they remain
> unchanged during the lifespan of the identified objects, and they are never
> reused or reassigned after the objects are deleted from the repository."

and

> "Each object in CMIS has a unique, immutable, and opaque object id. Object
> paths, on the other hand, are volatile and some objects cannot be reached by
> path."

That is our P1, verbatim, including the never-reuse-after-delete rule that our
tombstones depend on. And the rest of the mapping is uncomfortable in the best way:

| Ours | CMIS name |
|---|---|
| `document_id` | `cmis:objectId` — opaque, immutable, path-independent, never reused |
| per-provider cursor | **`changeLogToken`** + the Change Log service ("corresponds to the last change event in `changeEvents`") |
| `Capabilities.change_feed` tiers | **`capabilityChanges`** — repository-declared enum: `none` / `objectidsonly` / `properties` / `all` |
| `content_hash` | **`cmis:contentStreamHash`** — multi-valued string property carrying content hashes (CMIS 1.1; in practice an extension) |
| `versions` | `cmis:versionSeriesId` + version series / PWC model |
| Layer 1 connector | a CMIS *binding* (AtomPub / Browser / Web Services) |

`capabilityChanges` is the sharpest one: an ECM standard already ships the exact
insight our architecture doc argues for — that a repository must *declare* what
its change feed can tell you, and that "object ids only" is a distinct, weaker
tier from "properties" and from "all". Our capability axes are a rediscovery.

**JCR (JSR-170 / JSR-283, Apache Jackrabbit / Jackrabbit Oak / ModeShape).**
`mix:referenceable` mandates a protected, auto-created `jcr:uuid`; the docs state
it *"becomes possible to retrieve a node by its UUID, regardless of which path it
has"* and that the UUID is *"an immutable and invariant identifier (unlike the
path, which can change at any time)"*, assigned on creation, unique per
workspace. JCR 2.0 generalises this to an opaque identifier on **all** nodes.
Again: our P1, as a Java standard, since 2005.
[apache/jackrabbit-oak](https://github.com/apache/jackrabbit-oak) · Java ·
Apache-2.0 · 412 stars · active (it is the storage engine under Adobe AEM).

**Alfresco / Nuxeo / OpenKM** implement these: Alfresco's `NodeRef`
(`workspace://SpacesStore/<uuid>`) is a durable identity independent of path,
and Alfresco is CMIS-compliant including the change log. `openkm/document-management-system`
(Java, GPL-2.0, 850 stars) likewise.

**But — and this is why they are not competitors — CMIS and JCR are *repository*
standards, not *observer* standards.** They define identity for objects the
repository itself owns and mints ids for. Our problem is the strictly harder
inverse: maintain durable identity for documents living in someone else's
repository, read-only, where the provider may issue no stable id at all
(WebDAV, SFTP, plain S3) and no change log. CMIS assumes you *are* the
repository; we assume we never are. Neither spec says anything about caching
derived AI work by content hash, and CMIS's `capabilityChanges: none` case is
simply "you cannot do incremental" rather than our heuristic fallback.

**Verdict: component (vocabulary + capability enum worth adopting wholesale).**
Practical actions: rename our capability axes toward `capabilityChanges`-style
declared tiers, adopt CMIS's never-reuse-an-id rule explicitly, and consider
shipping a CMIS connector (Alfresco, Nuxeo, SharePoint all speak it) since it
gives us tier-1 identity + a change log token for free across many enterprise
repositories. `apache/chemistry` (OpenCMIS Java, `cmislib` Python) is the client.

### 5c. DAM / MAM — derived-renditions-by-asset, but keyed to the asset, not the content

| Project | Lang | Lic | Stars/status | ID | CUR | CAS | Verdict |
|---|---|---|---|---|---|---|---|
| [ResourceSpace](https://github.com/resourcespace/resourcespace) — mature OSS DAM | PHP | BSD-3 | active | yes (`resource` integer id; filename is a field) | no (upload/ingest, no external cursors) | no (previews keyed to resource id + size, regenerated per asset) | component (rendition model reference) |
| [Pimcore](https://github.com/pimcore/pimcore) — DAM + PIM + CMS | PHP | GPL-3.0/commercial | ~3.5k | yes (`Asset` id independent of `path`+`filename` columns) | no | partial (thumbnails cached per asset+config, not per content hash) | irrelevant as competitor |
| Phraseanet, Razuna | PHP/Java | GPL | low activity | yes | no | no | irrelevant |
| Bynder / Cloudinary (commercial) | — | — | — | yes (asset id, "derived asset" model) | no | partial (Cloudinary keys transformations by asset + transformation string, an artifact cache with a config dimension — closest commercial analogue of our artifact key) | component (design reference) |
| [immich-app/immich](https://github.com/immich-app/immich) — self-hosted photos | TS | AGPL-3.0 | ~70k, very active | partial (asset UUID; dedup by `checksum` on upload) | no | partial (thumbnails/ML keyed to asset id, dedup is at ingest) | irrelevant |
| [photoprism/photoprism](https://github.com/photoprism/photoprism) | Go | AGPL-3.0 | ~40k | **yes** (`PhotoUID`/`FileUID` survive renames; `FileHash` used to re-link moved files) | no | partial (thumbs cached by file hash — `.../<hash>_<size>.jpg`) | component (its "moved file re-linked by hash" logic is our tier-3 pairing, in production) |

The DAM lesson is real but narrow: **the industry has cached derived renditions
for 25 years, and almost always keys them to the asset id plus a transform spec,
not to a content hash.** Cloudinary's `asset + transformation-string` and
PhotoPrism's `hash_size.jpg` are the two exceptions worth studying — PhotoPrism's
thumbnail path is literally content-hash-keyed, and it re-links moved files by
hash, which is our tier-3 rename pairing shipped and battle-tested at scale.

### 5d. eDiscovery / legal hold / forensics — strongest requirements, no OSS ingest layer

The concepts we want are established here under names we were not searching:
**"custodian"**, **"document family"** (parent email + attachments as one unit),
**MD5/SHA-1 dedup across custodians** (vertical vs horizontal/global dedup),
**"near-dupe" and email threading**, **legal hold / preservation** (our
tombstones), and **EDRM XML / DAT+OPT load files** as the interchange format.
Commercial tools (Relativity, Nuix, Everlaw, Reveal) all do provider collection
(M365/Google Workspace/Slack) + global hash dedup + immutable custody records —
i.e. our whole design, closed-source, at enterprise prices.

**Open source: essentially nothing at this layer.** Autopsy/Sleuth Kit and plaso
are forensic *acquisition and timeline* tools over disk images, not
provider-connector ingest layers. hashlookup is a hash-reputation service. There
is no open-source eDiscovery ingest platform with connectors + global content
dedup + custody tombstones. Searches for one returned nothing (see G4).

**Two vocabulary items worth stealing:** *global (horizontal) dedup* — dedup
across custodians/sources, not just within one — is precisely our
"duplicates across providers are free", and it is the term to use when
explaining the value. And *document family* is a real gap in our model: our
identity is per-document, with no notion that an attachment belongs to a parent.

---

## Angle 1 — Python / PyPI

Searched via the PyPI JSON API (`pypi.org/pypi/<name>/json`), `site:pypi.org`,
and reading library source directly. `pypi.org/search` is JS-rendered as warned.

### The one that matters: LangChain's indexing API keys on content **and** location

`langchain-core` (MIT, 0.3.x, active) ships an indexing API that is the most
widely deployed near-miss of our P4, and its flaw is instructive. From
`libs/core/langchain_core/indexing/api.py`:

```python
content_hash  = _calculate_hash(document.page_content, algorithm=key_encoder)
metadata_hash = _calculate_hash(json.dumps(metadata, sort_keys=True), algorithm=key_encoder)
hash_         = _calculate_hash(content_hash + metadata_hash, algorithm=key_encoder)
return Document(id=hash_, ...)   # "Assign a unique identifier based on the hash."
```

So the document **id is a hash** — content-addressed, in the right spirit. But it
is a hash of content **combined with metadata**, and metadata conventionally
carries `source` (the path). A rename therefore changes `metadata_hash`, changes
the id, and the document is re-embedded as new; the `incremental` /
`scoped_full` cleanup modes (which need `source_id_key`, raising if absent) then
delete the old one. **A rename costs a full re-embed and breaks continuity — in
the most-used RAG library there is.** They separate the two hashes and then throw
the separation away by concatenating them; we keep them apart. That is the whole
difference, and it is a good one-line articulation of our value.

`RecordManager` stores `(key, namespace, group_id, updated_at)` — no provider
cursors, no tombstones, no location history.

**ID: no. CUR: no. CAS: partial (embeddings skipped when the combined hash is
unchanged). Verdict: component, and a cautionary tale.**

### Aleph (OCCRP) — implements our identity-resolution fallback, verbatim

[alephdata/aleph](https://github.com/alephdata/aleph) · Python · MIT · 2.4k
stars · **last push 2026-02-20** (maintenance mode). Investigative-journalism
platform for indexing large document sets (used by OCCRP for leaks).

From `aleph/model/document.py`:

```python
content_hash = db.Column(db.Unicode(65), nullable=True, index=True)
foreign_id   = db.Column(db.Unicode, unique=False, nullable=True, index=True)
parent_id    = db.Column(db.BigInteger, nullable=True, index=True)
```

and the lookup resolves **by stable foreign id if present, falling back to
content hash**:

```python
if foreign_id is not None:
    q = q.filter(Document.foreign_id == foreign_id)
elif content_hash is not None:
    q = q.filter(Document.content_hash == content_hash)
```

That is exactly our capability-driven identity resolution — "provider's stable id
where one exists, otherwise hash-based pairing" — in production since ~2016.
Plus `by_content_hash()` for global dedup and `parent_id`/`ancestors` for
document families (the eDiscovery concept from 5d).

**ID: partial** (durable within a collection; `foreign_id` is provider-supplied,
so it inherits provider limits, and there is no location history).
**CUR: no** (ingest is push/crawl-based; no provider delta cursors).
**CAS: partial** (content-hash dedup at ingest; extraction results are attached
to the document, not cached by hash for reuse).
**Verdict: component / strongest single validation of our identity-resolution
rule.** Read `aleph/model/document.py` before finalising ours.

### The rest of the Python ecosystem

| Package | Ver / date | Lic | What it is | ID | CUR | CAS | Verdict |
|---|---|---|---|---|---|---|---|
| [fsspec](https://pypi.org/project/fsspec/) | 2026.7.0 · 2026-07-28 | BSD-3 | unified filesystem interface (s3, gcs, sftp, webdav via `webdav4`, dropbox via `dropboxdrivefs`) | no (paths only) | no | no (has a local file cache keyed by path/URL) | **component — strong candidate dependency** |
| [cloudpathlib](https://pypi.org/project/cloudpathlib/) | 0.24.0 · 2026-04-30 | MIT | pathlib for S3/GCS/Azure | no | no | no | component (narrower than fsspec) |
| [apache-libcloud](https://pypi.org/project/apache-libcloud/) | 3.9.1 · 2026-04-21 | Apache-2.0 | multi-cloud abstraction incl. object storage | no | no | no | component (dated) |
| [airbyte-cdk](https://pypi.org/project/airbyte-cdk/) | 7.28.1 · **2026-08-21** | MIT | framework for writing connectors; `Cursor`/`StateManager`, file-based CDK with last-modified cursors | no (record-level, no file identity) | **yes** (state/cursor is its core competence) | no | **component — best-in-class cursor/state machinery** |
| [dlt](https://pypi.org/project/dlt/) | 1.30.0 · 2026-08-11 | Apache-2.0 | Python-first loading library; `dlt.sources.incremental`, pipeline state, `filesystem` source | no | **yes** | no | component |
| [singer-sdk / meltano](https://pypi.org/project/singer-sdk/) | 0.54.5 · 2026-06-16 | Apache-2.0 | Singer tap framework; bookmark-based state | no | yes | no | component |
| [unstructured](https://pypi.org/project/unstructured/) + `unstructured-ingest` | 0.25.2 · 2026-08-03 | Apache-2.0 | document partitioning + an ingest pipeline (Indexer→Downloader→Partitioner→Uploader) with connectors for Dropbox, SharePoint, S3, GDrive, SFTP | no — `FileData{identifier, source_identifiers{fullpath, rel_path}}`, identifier is connector-chosen | partial (`FileDataSourceMetadata.version`, `date_modified`, `permissions_version` — a ManifoldCF-style version string, no persisted cursor in the model) | no (local download cache keyed by `identifier`) | **component — likeliest source of our extraction layer** |
| [llama-index-core](https://pypi.org/project/llama-index-core/) | 0.14.24 · 2026-08-19 | MIT | 300+ readers/connectors; `IngestionPipeline` with a `docstore` upsert strategy (hash-based dedup by `doc_id` + `hash`) | no (`doc_id` is reader-chosen) | no | partial (`IngestionCache` keyed by node hash + transform name — closest thing in Python to our artifact key) | component (its `IngestionCache` key design is worth copying) |
| [dvc](https://pypi.org/project/dvc/) | 3.67.1 · 2026-03-31 | Apache-2.0 | data versioning; content-addressed object store, `.dvc` files map path→md5 | no (path→hash map, rename = new entry) | no | yes (storage + a run-cache keyed by dependency hashes — a real derived-work cache) | component (the `run-cache` model is our artifact cache for pipelines) |
| [docarray](https://pypi.org/project/docarray/) | 0.41.0 · 2025-03-21 | Apache-2.0 | multimodal doc data structure | no | no | no | irrelevant |
| [watchdog](https://pypi.org/project/watchdog/) | 6.0.0 · 2024-11-01 | Apache-2.0 | local FS events (incl. `FileMovedEvent`) | no | no | no | component (local connector only) |
| [fs](https://pypi.org/project/fs/) (PyFilesystem2) | 2.4.16 · **2022-05-02** | MIT | filesystem abstraction | no | no | no | irrelevant (unmaintained) |

**The shape of the Python ecosystem is clear:** cursor/state machinery is mature
and available (airbyte-cdk, dlt, singer); provider abstraction is mature
(fsspec); extraction is mature (unstructured, docling); derived-work caching
exists in narrow forms (`llama_index.IngestionCache`, `dvc` run-cache). **The
durable-file-identity layer that joins them does not exist as a package.** No
PyPI package was found whose purpose is "give documents in third-party storage a
stable id and track their movement."

---

## Angle 3 — Awesome lists

Mined the raw markdown of
[awesome-selfhosted](https://github.com/awesome-selfhosted/awesome-selfhosted)
(Document Management, Document Management–Institutional Repository, File Transfer
& Synchronization, File Transfer–Distributed Filesystems, Search Engines).

Yield was low, and that is itself the finding: **the entire "Document Management"
section is scan-and-file products** — Paperless-ngx, Papermerge, Mayan EDMS,
Docspell, SeedDMS, EveryDocs, Papra, SimpleDMS, I-Librarian — plus a cluster of
PDF signing tools. Every one of them *is* the repository: you upload into it, it
OCRs and tags, it owns the file. None of them connects read-only to an external
provider and none maintains identity for files it does not store. `ID: n/a,
CUR: no, CAS: no` across the board. Verdict: **irrelevant as competitors** —
they are the category our design is explicitly not in, which is worth being able
to say crisply.

Two genuinely new leads came out of it:

1. **Aleph** (Search Engines section) — covered above; the best find of the sweep
   for our identity-resolution rule.
2. **Institutional repositories** — DSpace (BSD-3, Java), Fedora Commons,
   InvenioRDM (CERN), EPrints, Islandora, Samvera. These introduce the
   **persistent identifier (PID)** vocabulary — Handle, DOI, ARK — an entire
   scholarly-infrastructure tradition built on "the identifier must outlive the
   location", with resolvers that map a durable id to a current URL. Same idea as
   our `document_id`, at web scale, with a 25-year literature. `ID: yes` by
   construction; `CUR: no`; `CAS: no`. **Verdict: component (vocabulary).** If we
   ever need to justify why identity must not be the path, "this is why DOIs
   exist" is the shortest argument available.

`awesome-rag` / `awesome-enterprise-search` added nothing not already covered by
Angle 2's topic sweep — the same fifteen RAG platforms recirculate.

---

## G1. The ten most relevant things found, most threatening first

| # | Thing | Why it threatens us | ID | CUR | CAS | Verdict |
|---|---|---|---|---|---|---|
| 1 | **[Spacedrive](https://github.com/spacedriveapp/spacedrive)** (Rust, 38.8k) | Its v2 data model *is* our Layers 2–3: `Entry.uuid` / `ContentIdentity` / `Sidecar`-links-to-content ("one thumbnail serves all duplicate files"). Only genuine near-duplicate of our registry. | yes | **no** | yes | near-duplicate (of half) |
| 2 | **[Onyx](https://github.com/onyx-dot-app/onyx)** (Python, 31.7k) | Owns the product category and the connector breadth. If it ever adds an identity substrate it becomes us with 30k stars of distribution. | partial | partial | no | competitor |
| 3 | **[Tencent/WeKnora](https://github.com/Tencent/WeKnora)** (Go, 20.3k) | `FetchIncremental(cursor)` + `resources{handle, physical_path, location_hash, content_hash}` = our cursor model plus half our identity model, already shipped. | partial | **yes** | no | competitor |
| 4 | **CMIS 1.0/1.1** (OASIS standard) | Not a project — a *standard* that already defines `cmis:objectId` (opaque, immutable, path-independent, never reused), `changeLogToken`, `capabilityChanges` tiers, `cmis:contentStreamHash`. Three of our four pillars are prior art with spec names. | yes | yes | partial | component / must-read |
| 5 | **[Aleph](https://github.com/alephdata/aleph)** (Python, 2.4k) | Implements our identity-resolution fallback exactly: match on `foreign_id`, else on `content_hash`. Plus `parent_id` document families. Slowing, but directly overlapping. | partial | no | partial | component |
| 6 | **[elastic/connectors](https://github.com/elastic/connectors)** (Python, 133) | `get_docs_incrementally(sync_cursor)` + `incremental_sync_enabled` capability flag + timestamp-cursor fallback = our Layer 1 contract, maintained, with 30 providers. | partial | yes | no | component |
| 7 | **[Perkeep](https://github.com/perkeep/perkeep)** (Go, 7.2k) | permanode (signed random number) + claims + content-addressed blobs = our documents + history + content objects, in their purest form. Dormant, so a design threat only. | yes | no | partial | component |
| 8 | **[Nextcloud server](https://github.com/nextcloud/server)** (PHP) | `UPDATE filecache SET path=… WHERE fileid=…` — durable id + subtree move, in production for 15 years. Proves the schema; also happens to be one of our providers. | yes | partial | no | component / provider |
| 9 | **LangChain indexing API** (`langchain-core`) | Hashes content and metadata separately and then concatenates them into the doc id, so a rename re-embeds. Ubiquitous, and the sharpest one-line contrast with our design. | no | no | partial | component |
| 10 | **[Apache ManifoldCF](https://github.com/apache/manifoldcf)** (Java, 86) | `MODEL_ADD_CHANGE_DELETE` capability tiers and the "version string must include everything affecting processing" rule are our capability axes and artifact key, from 2010. | no | partial | no | component |

Runners-up worth a mention: **[PhotoPrism](https://github.com/photoprism/photoprism)**
(re-links moved files by hash; thumbnails stored at `<hash>_<size>.jpg` — our
tier-3 pairing and content-keyed derivatives, shipped), **DataHub stateful
ingestion** (checkpoint + soft-delete-the-difference), **rclone**
(70 backends behind one interface, and an explicit statement that rename
tracking is stateless — the negative case for our whole thesis),
**`llama_index.IngestionCache`** (keyed by node hash + transform name),
**JCR `mix:referenceable`** (`jcr:uuid`, path-independent, since 2005),
**restic/Kopia** (chunk CAS makes rename bandwidth-free but path-keyed scanning
makes it work-expensive), and **ownCloud CS3 `ResourceId{storage_id, space_id,
opaque_id}`**.

## G2. Genuine near-duplicates

**One, and it is half of our system: Spacedrive.**

Stated plainly: Spacedrive's v2 core data model is a near-duplicate of our
Layers 2 and 3. `Entry{uuid, name, parent_id, content_id}` is our documents +
locations; `ContentIdentity{content_hash, integrity_hash, entry_count}` is our
content objects; `Sidecar`→`ContentIdentity` with "one thumbnail serves all
duplicate files" is our derived-artifact cache; and `UserMetadata` scoped to
*either* `entry_uuid` *or* `content_identity_uuid` is our object-versus-bytes
distinction as a schema constraint. Anyone who claims our registry design is
novel should be shown that page.

**No near-duplicate of the whole system was found**, after all five angles. The
gap is consistent and it is always in the same place — **nothing pairs a durable
identity substrate with read-only, cursor-driven, capability-aware ingestion from
third-party providers.** The two halves exist separately and maturely:

- Identity + content addressing: Spacedrive, Perkeep, JCR/CMIS, Nextcloud, Alfresco, restic.
- Cursors + provider connectors: elastic/connectors, airbyte-cdk, dlt, Onyx, WeKnora, DataHub stateful ingestion.

The reason the join is empty is structural, not accidental: **every system with
durable identity is the repository that mints the ids.** CMIS, JCR, Nextcloud,
Alfresco, Perkeep, Spacedrive, restic — all of them own the storage. Our premise
is that we never own it, and must maintain identity for objects in a repository
that may not offer one. That is the genuinely unoccupied position, and it is a
sharper claim than "we are building a document platform".

The two closest partial claims, so the record is honest:
- **WeKnora** already ships cursors + a durable `handle` over a mutable
  `physical_path` — but for storage blobs, not documents, with no location
  history and no artifact cache.
- **Aleph** already ships "stable id if present, else content hash" identity
  resolution — but with no provider cursors.

## G3. Three things to adopt as dependencies instead of building

1. **`fsspec` (BSD-3, active) for provider I/O — under our own connector interface.**
   It already speaks S3, SFTP, WebDAV (`webdav4`), Dropbox (`dropboxdrivefs`),
   Azure, GCS, HTTP, plus local, with a consistent `ls`/`info`/`open` surface and
   a checksum hook. It gives us `get_content`, `get_metadata`, `resolve_path` and
   most of `enumerate` for the tier-2/3 providers essentially free. It gives us
   **nothing** for `list_changes` — which is correct, because that is the part
   only we are building. Keep `connectors/base.py` as the contract and let
   individual connectors use fsspec internally; do not let fsspec's path-centric
   model leak past Layer 1.

2. **`airbyte-cdk` (MIT, released 2026-08-21) — or its cursor/state design — for
   cursor persistence and resumability.** Cursor state, incremental checkpointing,
   partitioned resumable reads and failure-mid-sync recovery is exactly the
   machinery we would otherwise reimplement, and it is a solved problem there.
   If taking the dependency is too heavy (it is a large package), then at minimum
   copy its `Cursor` / `StateManager` split, and copy **DataHub's stateful
   ingestion** pattern for scan-based providers: persist the observed id set per
   sync, soft-delete the difference. That pairing covers both our
   `change_feed=True` and `change_feed=False` paths.

3. **`unstructured` / `unstructured-ingest` (Apache-2.0, active) for Layer 3
   extraction — keyed by *our* content hash, not theirs.** Partitioning, OCR,
   table extraction and format coverage are commodity and expensive to maintain.
   Take the partitioners; discard `FileData.identifier` and the download cache,
   because their cache is keyed by connector-chosen identifier (i.e. by location)
   and ours must be keyed by content hash. Pair it with
   `llama_index.IngestionCache`'s key design (node hash + transform name) as the
   reference for our `content_hash + processor + version + config` key.

Honourable mention, not a dependency but a cheap connector: **ship a CMIS
connector** via `cmislib`/Apache Chemistry. One connector buys tier-1 identity
(`cmis:objectId`) plus a real change cursor (`changeLogToken`) across Alfresco,
Nuxeo, OpenText, IBM FileNet and SharePoint — the best identity-per-unit-effort
in the whole provider landscape.

## G4. Negative results — searches and framings that returned nothing

These matter: they say the category is genuinely unnamed *in the ecosystem we
were searching*, even though (see 5b) it is well named in one we were not.

**Returned nothing relevant:**
- `"document sync engine"`, `"connector framework rag incremental"`,
  `"content addressed document store"`, `"document management dedup hash"` as
  GitHub repo searches — free-text repo search on GitHub is now dominated by
  AI-generated repos and returned pure noise for every one of these.
- GitHub **topic** `content-addressable` — 20 results, all either IPFS
  reimplementations, canonical-JSON libraries, or single-author agent-memory
  experiments. **Not one document-oriented project.** The topic that should have
  found us finds nobody.
- GitHub code search for `"durable identity"`, `"delta cursor" "rename"`,
  `"content_hash" "tombstone"` — thousands of hits, essentially all
  agent-scaffolding and AI-memory repos from 2026. The phrase "durable identity"
  has been colonised by LLM-memory projects and is now useless as a search term.
- PyPI: **no package exists** for `content-addressable-store`, `cas-store`, or
  `py-cas` (as a document store). `pyfilesystem2` and `libcloud` are not the
  distribution names. There is no PyPI package whose stated purpose is durable
  file identity across providers.
- `"unified storage api"`, `"file identity"`, `"document registry"`,
  `"cursor sync"` on PyPI — nothing. `"multi cloud storage"` returns only
  fsspec/libcloud/cloudpathlib, i.e. path-based abstractions.
- **Open-source eDiscovery ingest platform** — searched; does not exist. The
  concepts (global hash dedup across custodians, document families, legal hold)
  are only implemented in closed commercial tools. This is arguably the most
  interesting void found: the requirements are strictest there and the OSS supply
  is zero.
- **Awesome-selfhosted "Document Management"** — 19 entries, zero with external
  read-only connectors. The list's own taxonomy has no bucket for what we do.

**What the negative results actually mean.** Two conclusions, and they point
opposite ways:

1. In the modern (Python/RAG/self-hosted) ecosystem, the category is **unnamed
   and unoccupied**. There is no word for "durable identity layer over
   third-party storage", no GitHub topic for it, and no PyPI package. Every
   search term we tried either returns path-based storage abstractions or
   AI-memory noise.
2. But it is **not unnamed in ECM**. It is called object identity, and the
   change-feed capability tiering we thought we were inventing is
   `capabilityChanges`. The correct reading is not "nobody has thought about
   this" — it is "the enterprise-content world solved it for repositories they
   own, twenty years ago, and nobody has ported it to the read-only observer
   case." That is a much better story than novelty, and it comes with vocabulary,
   a capability enum, and an off-the-shelf connector protocol we can adopt.

---

## Provenance note

Claims are graded by how they were established, because that matters for how
much weight to put on them.

**Verified against primary source** (code, schema, or spec text read during this
sweep): Onyx (`connectors/interfaces.py`, `connectors/models.py`,
`db/models.py`, `dropbox/connector.py`, `sharepoint/connector.py`),
elastic/connectors (`libs/connectors_sdk/source.py`, `sources/dropbox/*`,
`sources/sharepoint/sharepoint_online/*`), WeKnora (`migrations/sqlite/000000_init.up.sql`
and the data-source dev doc), Nextcloud (`lib/private/Files/Cache/Cache.php::moveFromCache`),
LangChain (`langchain_core/indexing/api.py`), Aleph (`aleph/model/document.py`),
unstructured-ingest (`data_types/file_data.py`), rclone (`docs/content/docs.md`),
Spacedrive (v2 data-model doc), ManifoldCF and CMIS/JCR (spec and doc text),
DataHub (docs on URN + stateful ingestion), all PyPI versions/dates (JSON API),
all GitHub stars/licences/push dates (`gh api`).

**Asserted from prior knowledge, not verified this session** — treat as
hypotheses to check if any becomes load-bearing: the DAM table rows
(ResourceSpace, Pimcore, Phraseanet, Bynder/Cloudinary, Immich), PhotoPrism's
`<hash>_<size>.jpg` thumbnail path and hash-relinking, Syncthing's version
vectors, ownCloud CS3 `ResourceId`, Nutch's `MD5Signature`/CrawlDb,
`llama_index.IngestionCache`'s exact key, `dvc`'s run-cache, and the
airbyte-cdk / dlt / singer cursor internals (versions and licences for those
*are* verified; the internals are not).

**Search coverage limits.** GitHub code search rate-limited partway through, so
the code-search angle is thinner than intended — though its yield was near-zero
noise anyway (see G4). The WebSearch budget (200 calls) was exhausted during
Angle 5, so Angle 1's tail and Angle 3 lean on the PyPI JSON API, raw-file reads
and awesome-list markdown rather than search. Not covered at all: commercial
eDiscovery internals (closed), and non-English-language ecosystems beyond
WeKnora.
