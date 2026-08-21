# Competitor research — self-hosted Document Management Systems

**Question:** is `kb` redundant given Paperless-ngx, Mayan EDMS, Docspell, Papermerge, Teedy?

**Method:** shallow clones of each upstream repo read directly, plus official docs and
GitHub/GitLab API for maintenance data. No marketing copy, no recollection. Every claim
below cites a file path in the upstream repo or a URL. Where a claim could not be
verified from source it is labelled *unverified*.

Repos read (cloned 2026-08-21):

| Product | Upstream | Commit read |
|---|---|---|
| Paperless-ngx | `github.com/paperless-ngx/paperless-ngx` | `bbcd6af` (2026-08-21) |
| Docspell | `github.com/eikek/docspell` | tip of `master` (2026-08-19) |
| Mayan EDMS | `gitlab.com/mayan-edms/mayan-edms` | tip |
| Papermerge | `github.com/papermerge/papermerge-core` | tip |
| Teedy | `github.com/sismics/docs` | tip |

**Headline result:** every one of the five is a **consume-and-own** system. All five
copy bytes into a store they control, and four of the five *delete or move the
original* as part of ingestion. None of them has a concept of an external source that
remains the system of record, and none has a cursor-based incremental sync against
one. The category's identity model is strong *inside its own repository* and does not
extend past the ingestion boundary — which is exactly the boundary `kb` is built on.

That does **not** make the category uninteresting. §G3 is the part that matters: what
15 years of DMS work has established about versioning, audit, and originals that a new
project would get wrong.

---

## 1. Paperless-ngx

GPL-3.0. 44.5k stars, 397 contributors, v3.0.5 released 2026-08-01, pushed daily
(`api.github.com/repos/paperless-ngx/paperless-ngx`, read 2026-08-21). By far the
healthiest project in the category.

### A. Ownership model — owns, and deletes the original

**A1. Ingests and owns.** Bytes are copied into `PAPERLESS_MEDIA_ROOT` and the path is
written back onto the document row. `src/documents/models.py:265` —
`filename = models.FilePathField(..., help_text="Current filename in storage")`, with
`archive_filename` alongside it. Paperless then *rewrites that path itself* whenever
metadata changes: `src/documents/signals/handlers.py:434`
`update_filename_and_move_files(...)`, which calls `shutil.move(old_source_path,
instance.source_path)` at `:592` and `:602`. Paperless owns the filesystem layout
(`PAPERLESS_FILENAME_FORMAT`) and treats the on-disk path as a *derived* attribute of
the DB row. That is the opposite of federation, but it is the right internal design —
see §G3.

**A2. No federation.** There is no source/connector abstraction anywhere in the tree.
Ingestion channels are: the consume directory
(`src/documents/management/commands/document_consumer.py`), the REST/web upload, and
IMAP mail (`src/paperless_mail/`). None of them models a remote system of record. An
S3/NFS mount can back `MEDIA_ROOT`, but that is paperless's *own* store, not an
indexed external source. Searching the tracker for the federation request finds
nothing: `nextcloud in:title` → **0 results**, `webdav in:title` → **0 results**,
`"existing folder structure"` → **0 results**
(`api.github.com/search/issues`, 2026-08-21). The only "external storage" hit is
[#7193](https://github.com/paperless-ngx/paperless-ngx/pull/7193), *"schedule a export
to allow backing up to external storage"* — outbound backup, not inbound indexing.

**A3. The consume directory original is deleted.** Not moved — `unlink`ed.
`src/documents/consumer.py:735-745`:

```python
# Delete the file only if it was successfully consumed
self.log.debug(f"Deleting original file {self.input_doc.original_file}")
self.input_doc.original_file.unlink()
```

The docs are explicit and even warn about it — `docs/usage.md:163-181`:

> You should think of this folder as a temporary location, as files will be re-created
> inside Paperless-ngx and removed from the consumption folder.
>
> !!! warning
>     Files found in the consumption directory that are consumed will be removed from
>     the consumption directory and stored inside the Paperless-ngx file structure

So pointing paperless at a Dropbox folder does not index it; it *empties* it. There is
no flag to leave the original in place. For IMAP, the post-action is configurable and
does mutate the source: `src/paperless_mail/models.py:125-130` —
`DELETE`, `MOVE`, `MARK_READ`, `FLAG`, `TAG`.

### B. Identity

**B1.** Autoincrement integer PK (Django default; `class Document(SoftDeleteModel,
ModelWithOwner)` at `src/documents/models.py:157` declares no `id`). Stable for the
lifetime of the row, meaningless across installs — an export/import renumbers.

**B2. The rename test: fails by construction.** A rename in the source before ingestion
is invisible: the file is a *new* arrival in the consume directory, and the only prior
knowledge paperless has of any file is its checksum. If the bytes are unchanged, the
duplicate path (B5) fires; if the bytes changed too, it becomes a second unrelated
document. `original_filename` (`models.py:283`) records the name at upload time and is
never reconciled against anything.

**B3. The move test: n/a.** There is no path concept for source files. Paperless's own
`storage_path` (`models.py:147`) is a *template* it applies to its own store; changing
it triggers `shutil.move` of paperless's copy (`handlers.py:592`), and identity is
untouched because identity is the row. Internally correct; externally absent.

**B4. Delete → restore: genuinely good, inside its own store.** `Document` extends
`SoftDeleteModel` (django-softdelete), with a `deleted_at` column and a trash retention
window. `docs/usage.md:773-779`:

> When you first delete a document it is moved to the 'trash' until either it is
> explicitly deleted or it is automatically removed after a set amount of time has
> passed… all files and database content remains intact and can be restored at any
> point up until that time.

`PAPERLESS_EMPTY_TRASH_DELAY` defaults to 30 days
(`docs/configuration.md:1825`). Note the caveat at `docs/usage.md:779`: once the trash
is emptied, `PAPERLESS_EMPTY_TRASH_DIR` keeps only the original and archive *files* —
"all database information is permanently removed". Restore after that point recovers
bytes, not intelligence. `kb`'s tombstone keeps the intelligence and drops nothing.

**B5. The duplicate test — and the crucial finding: derived work is NOT reused.**
`src/documents/consumer.py:976-1027`, `pre_check_duplicate()`:

```python
checksum = compute_checksum(Path(self.input_doc.original_file))
existing_doc = Document.global_objects.filter(
    Q(checksum=checksum) | Q(archive_checksum=checksum),
)
```

Two migrations in this history are worth more to us than the feature itself:

- **`src/documents/migrations/0016_sha256_checksums.py`** — the checksum was originally
  **MD5** and had to be bulk-recomputed to SHA-256 across every stored file
  (`recompute_checksums`, streaming in 64 KiB chunks, `_BATCH_SIZE = 500`). A hash
  column with no algorithm tag is a migration you will pay for later.
- **`src/documents/migrations/0005_alter_document_checksum_unique.py`** (generated
  2026-01-14) — this migration exists solely to **drop `unique=True` from
  `checksum`**. After years of shipping, they concluded that "same bytes ⇒ same
  document" is false and removed the constraint that encoded it. Directly relevant to
  us: see §G3.

SHA-256 over the original bytes, matched against both `checksum` and
`archive_checksum` (so a re-fed archive PDF is caught too), and it searches
`global_objects` so trashed documents count — the status enum even has
`DOCUMENT_ALREADY_EXISTS_IN_TRASH`. That is careful, mature work.

But look at what it does with a hit. Nothing, by default:

> `PAPERLESS_CONSUMER_DELETE_DUPLICATES` — As of version 3.0 Paperless-ngx allows
> duplicate documents to be consumed by default, _except_ when this setting is
> enabled. When enabled, Paperless will check if a document with the same hash already
> exists in the system and delete the duplicate file from the consumption directory
> without consuming it. Defaults to false.
> — `docs/configuration.md:1349-1355`

So out of the box in v3.0, feeding paperless the same PDF twice produces **two
documents and two full OCR runs**. With the flag on, the second file is `unlink`ed
(`consumer.py:1006`) and a `ConsumeFileDuplicateError` is raised — the arrival is
discarded, not linked. Either way, there is **no path where OCR output is shared
between two documents with identical content**. Which follows inevitably from E1.

### C. Sync

**C1. No cursor, no incremental sync against a source.** The consume watcher is inotify
(with a polling fallback) over a local directory, plus a stability delay before
handing off: `document_consumer.py:75` `class FileStabilityTracker`, `:186` `class
ConsumerFilter`. Its state is "files I have seen this run", not a resumable cursor
against a remote change feed. Comments throughout betray the ownership assumption —
`:561` *"files whose consume tasks have not yet removed them from disk"*.

**C2. A post-ingest change in the source is invisible.** There is no source to watch:
the original is gone. Paperless does verify *its own* copies —
`src/documents/sanity_checker.py:4-5` (*"Verifies that all documents have valid files,
correct checksums… Reports orphaned files in the media directory"*), `_check_original`
at `:215` recomputes the checksum. That detects corruption of paperless's store; it has
no opinion about the outside world.

**C3. Deletions in a source: not modelled.** Deletion is a user action in the UI/API
against paperless's own row.

### D. History — the strongest in the category on two of four axes

**D1. Location history: none for external paths.** Only the current `filename` /
`archive_filename` are stored, and they are overwritten in place by
`update_filename_and_move_files`. No prior-path table.

**D2. Content version history: yes, and recently added.** `src/documents/versioning.py`
plus `root_document` / `version_index` on the Document model
(`models.py:313`, unique constraint on `("root_document", "version_index")` at
`:347`). A version is *itself a full `Document` row* pointing at a root — note the
comment at `versioning.py:19-21`: *"an existing document can be merged in as a
version"*, so two independently-ingested documents can be retroactively stitched into
one version chain. That is a nice affordance, and it is manual, not derived from source
observation.

`ConsumerPlugin._create_version_from_root` (`src/documents/consumer.py:247-285`) shows
exactly what a version is:

```python
version_doc = Document(
    root_document=root_doc_frozen,
    version_index=next_version_index + 1,
    checksum=compute_checksum(file_for_checksum),
    content=text or "",
    page_count=page_count, mime_type=mime_type,
    original_filename=self.filename,
    ... title=root_doc_frozen.title, created=root_doc_frozen.created,
)
```

Each version carries **its own `content`** — i.e. its own full OCR output — and its own
checksum, and `root_document` is `on_delete=CASCADE` with an explicit cascade delete at
`models.py:515-516`. So the version model inherits the "no content-addressed cache"
problem in triplicate: re-adding a byte-identical file as a new version re-OCRs it, and
version history is bounded by the root row's lifetime rather than being independent
history.

**D3. Tombstones: soft delete with a bounded window** (see B4). Not permanent
tombstones; DB rows are eventually purged.

**D4. Audit log: yes, and good.** `django-auditlog`, registered at
`src/documents/models.py:1320-1331` behind `settings.AUDIT_LOG_ENABLED`:

```python
auditlog.register(Document, m2m_fields={"tags"}, exclude_fields=["content_length", "modified"])
auditlog.register(Correspondent); auditlog.register(Tag); auditlog.register(DocumentType)
auditlog.register(Note); auditlog.register(CustomField); auditlog.register(CustomFieldInstance)
```

Field-level before/after diffs including m2m tag changes, with an actor, surfaced as a
"History" tab. `docs/usage.md:765-769`: *"As of version 2.7, Paperless-ngx automatically
records all changes to a document"*, on by default. `kb` has an append-only event log,
which is a different thing — see §G3.

### E. Architecture

**E1. Derived work is tied to the document row, not to content. This is the decisive
finding.** Everything derived is addressed by document PK:

- Extracted text is a **column on the document**: `content = models.TextField(...)`
  (`models.py:184`), with a generated `content_length` beside it.
- Files are addressed by the row's own path fields, and the archive checksum is written
  onto the row after conversion (`consumer.py:718`
  `document.archive_checksum = compute_checksum(document.archive_path)`).
- Caches key on the PK: `src/documents/caching.py:138` `f"doc_{document_id}_suggest"`,
  `:266` `f"doc_{document_id}_metadata"`, `:346` `f"doc_{document_id}_thumbnail_modified"`.

`checksum` exists purely as a *gate* at the door (B5) and as an integrity check
(`sanity_checker._check_original`). It is never a cache key. There is no content-object
table. Consequently: two documents with identical bytes get two OCR runs, and a
reprocess throws away and regenerates rather than looking up. `kb`'s P4 — artifacts
keyed on `content_hash + processor + version + config` — has no analogue here.

**E2. Enrichment is pluggable, but only at the consume step and only in-tree.**
`src/documents/plugins/base.py` defines a genuinely well-specified interface
(`ConsumeTaskPlugin` with `able_to_run` / `setup` / `run` / `cleanup`, documented to
RFC 2119). But the plugin list is a hardcoded literal —
`src/documents/tasks.py:198-213`:

```python
plugins: list[type[ConsumeTaskPlugin]] = (
    [ConsumerPreflightPlugin, ConsumerPlugin] if input_doc.root_document_id is not None
    else [ConsumerPreflightPlugin, AsnCheckPlugin, CollatePlugin, BarcodePlugin,
          AsnCheckPlugin, WorkflowTriggerPlugin, ConsumerPlugin]
)
```

There is no DAG and no dependency declaration; it is an ordered list run once at ingest.

There *is*, however, a real out-of-tree extension point as of v3.0 — for **parsers**,
not for enrichment. `src/paperless/parsers/registry.py:234`:

```python
eps = entry_points(group="paperless_ngx.parsers")
```

`ParserRegistry.discover()` (`:216-240`) loads third-party parser classes from Python
entry points, validates the required class attributes, and ranks candidates by score in
`get_parser_for_file` (`:332`). Shipped as *"Feature: document parser plugin framework"*
([#12294](https://github.com/paperless-ngx/paperless-ngx/pull/12294), `docs/changelog.md:219`).
So a third party can add support for a new *file type*; a third party still cannot add a
new *kind of intelligence* about a file. Other out-of-tree extension is via shell hooks
(`run_pre_consume_script` / `run_post_consume_script`, `consumer.py:288` / `:330`) and
the Workflow system's webhook actions (`models.py:1597` `WorkflowActionWebhook`).

**E3. Stack.** Django + DRF, Celery/Redis, PostgreSQL/SQLite/MariaDB, Angular frontend
(`src-ui/`), OCRmyPDF + Tesseract, Whoosh→LanceDB for search, Docker. Also `src/paperless_ai/`
— an LLM/RAG add-on now in-tree.

### F. Practicalities

**F1.** GPL-3.0 (`LICENSE`). Community fork of the abandoned paperless-ng, itself a
fork of paperless. Health is excellent: 397 contributors, 11 open issues (they triage
aggressively), releases roughly weekly during the 3.0 line.

**F2. Scale.** Real deployments reach six figures — [#2615](https://github.com/paperless-ngx/paperless-ngx/issues/2615)
*"[BUG] Correspondents in documents list are not loaded beyond 100k"* is a bug report
from someone past 100k documents, and [#13167](https://github.com/paperless-ngx/paperless-ngx/pull/13167)
*"Performance: add DB indexes for common query/sort patterns"* is ongoing scale work.
So: proven to ~100k+, with friction.

**F3. Issue searches** (`api.github.com/search/issues`, 2026-08-21):

| Query | Total | Notable |
|---|---|---|
| `external storage in:title` | **1** | #7193 — outbound *backup*, not indexing |
| `nextcloud in:title` / `webdav in:title` | **0** / **0** | the federation request is not even asked |
| `"existing folder structure"` | **0** | — |
| `duplicate in:title` | 63 | [#13326](https://github.com/paperless-ngx/paperless-ngx/issues/13326) *"Duplicate detection cannot catch duplicates when a pre-consume script modifies the document"* — checksum-at-the-door is brittle to any byte-level transform |
| `re-OCR in:title` | 5 | [#2025](https://github.com/paperless-ngx/paperless-ngx/pull/2025) *"Add info that re-do OCR doesnt automatically refresh content"*; [#13263](https://github.com/paperless-ngx/paperless-ngx/issues/13263) *"Remote OCR (Azure AI) re-OCRs digital PDFs and causes duplicate text layers"* |
| `reprocess in:title` | 8 | [#11956](https://github.com/paperless-ngx/paperless-ngx/issues/11956), [#12952](https://github.com/paperless-ngx/paperless-ngx/issues/12952) *"Metadata Archive File Size Not Updating with Reprocess"*, [#10162](https://github.com/paperless-ngx/paperless-ngx/issues/10162) / [#12034](https://github.com/paperless-ngx/paperless-ngx/issues/12034) cross-device link failures |

The reprocess bug cluster is symptomatic of E1: because derived state is scattered
across row columns and files rather than being one immutable artifact keyed by content,
regenerating it leaves things inconsistent.

### Verdict on Paperless-ngx

Not a substitute; it is the **anti-pattern our VISION names by name**. It is also the
best-engineered thing in the category and worth stealing from on audit log, trash
semantics, and the discipline of treating its own on-disk path as derived from the row
rather than as identity.

---

## 2. Docspell

AGPL-3.0-or-later (`LICENSE.txt`; SPDX headers on every source file). 2.3k stars,
46 contributors. **Last stable release v0.43.0, 2025-03-15** — 17 months before this
was written — but commits continue (tip `2026-08-19`, mostly dependency merges plus
occasional features such as [#3338](https://github.com/eikek/docspell/pull/3338)) and a
rolling `nightly` tag is published (2026-08-19). Effectively: alive, single-maintainer
pace, stable-release cadence has stalled.

Architecturally the most sophisticated of the five, and the closest to some of `kb`'s
ideas — which makes its limits the most instructive.

### A. Ownership model — owns, with a pluggable *own* backend

**A1. Ingests and owns.** Bytes go into a Docspell-managed store keyed by a
Docspell-issued id. `modules/common/src/main/scala/docspell/common/FileKey.scala`:

```scala
final case class FileKey(collective: CollectiveId, category: FileCategory, id: Ident) {
  override def toString = s"${collective.value}/${category.id.id}/${id.id}"
}
```

Note what the key is *not*: it is not the checksum, and it is not a path. It is
`collective / category / random-id`. The checksum lives beside it as a column —
`modules/store/src/main/resources/db/migration/postgresql/V1.0.0__initial_database.sql:1-9`:

```sql
CREATE TABLE "filemeta" (
  "id" varchar(254) not null primary key,
  "timestamp" varchar(40) not null,
  "mimetype" varchar(254) not null,
  "length" bigint not null,
  "checksum" varchar(254) not null,
  "chunks" int not null,
  "chunksize" int not null
);
```

**A2. No federation.** The store backend is configurable —
`modules/restserver/src/main/resources/reference.conf:474-501` offers
`default-database`, `file-system`, and `s3`/MinIO, with a "copy files" task to migrate
between them. This is worth calling out explicitly because it is the single most
likely thing to be mistaken for federation: **these are Docspell's own storage
backends, not indexed external sources.** Pointing the `s3` store at a bucket does not
index that bucket's existing contents; it tells Docspell where to *put* its own bytes.
Note also `:472` — *"IMPORTANT NOTE: All nodes must have the exact same file store
configuration!"* — a single-store assumption, the opposite of multi-source.

Docspell's `source` table
(`V1.0.0__initial_database.sql:45`) is *not* a connector either: a "source" is a named
upload URL/token so a scanner or script can POST in. Inbound channels are: REST upload,
source URLs, the integration endpoint, IMAP mailbox scanning, and the `dsc` CLI.

**A3. Watch/consume: client-side, and it does not touch the original.** Docspell has no
in-server watch folder; the job is done by the separate `dsc` CLI
(`github.com/eikek/dsc`), documented at
[docspell.org/docs/tools/cli/](https://docspell.org/docs/tools/cli/): `watch` monitors
directories, `upload --poll` periodically re-traverses one where inotify cannot work
("NFS or SAMBA"). This is the **only source-non-destructive ingestion in the entire
category** — `dsc` reads and POSTs; the original stays where it is. But that leaves the
external file and the Docspell item permanently unrelated afterwards: no source id, no
path recorded as a location, no reconciliation.

For IMAP, the source *is* mutated, configurably —
`modules/joex/src/main/scala/docspell/joex/scanmailbox/ScanMailboxTask.scala:286-299`,
`postHandle`: if `targetFolder` is set it calls `a.moveMail(mh.mh, folder)`; otherwise
if `deleteMail` it calls `a.deleteMail(mh.mh)`.

### B. Identity

**B1.** `item.itemid varchar(254)` primary key
(`V1.0.0__initial_database.sql:107`) — an opaque `Ident` (random string), not an
autoincrement. Better than paperless: portable across installs, no renumbering on
export. Attachments have their own `attachid` (`:132`), and each points at a
`filemetaid`.

**B2 / B3. Rename and move: no source identity to lose or keep.** No path column, no
source object id, no location table. A source-side rename before ingestion is invisible
in the same way as paperless — *except* that the dedup path behaves interestingly, see
B5.

**B4. Delete → restore: soft delete with a scheduled purge.**
`modules/common/src/main/scala/docspell/common/ItemState.scala:31` — `case object
Deleted extends ItemState`, so trashing is a state transition on the item, not a row
deletion, and `validStatesAndDeleted` (`:55`) lets queries opt into seeing it. The purge
is a per-collective scheduled task:
`V1.25.0__add_empty_trash.sql` creates `empty_trash_setting(cid, schedule, created)`.
Same shape as paperless: recoverable within a window, then genuinely gone.

**B5. The duplicate test — the most interesting implementation in the category, and it
still throws the arrival away.** Two layers:

*Client side:* `dsc upload` queries the API by checksum before sending —
"By default, duplicate files are detected and not uploaded"
([docspell.org/docs/tools/cli/](https://docspell.org/docs/tools/cli/)). Bytes never
cross the wire.

*Server side:*
`modules/joex/src/main/scala/docspell/joex/process/DuplicateCheck.scala` runs as a stage
of the processing pipeline (wired in at `process/ItemHandler.scala:50`), gated on
`ctx.args.meta.skipDuplicate`:

```scala
private def checkDuplicate[F[_]](ctx: Context[F, Args])(fm: RFileMeta): ConnectionIO[FileMetaDupes] = {
  val excludes = ctx.args.files.map(_.fileMetaId).toSet
  QItem.findByChecksum(fm.checksum.toHex, ctx.args.meta.collective, excludes)
       .map(v => FileMetaDupes(fm, v.nonEmpty))
}
```

and on a hit (`deleteDuplicate`, `:53-63`):

```scala
ctx.logger.info(s"Deleting duplicate file $fname!") *> store.fileRepo.delete(fd.fm.id)
```

then `removeDuplicates` (`:38-47`) filters the file out of the job args, and if every
file was a dupe the job ends with the message at `ItemHandler.scala:168`: *"No files to
process! Either no files were given or duplicate check removed all."*

Read that carefully, because it is the sharpest distinction between this category and
`kb`. Docspell's dedup is **arrival suppression**, not identity resolution. OCR is not
re-run — good — but nothing records that the same content was seen at a second place.
There is no link, no second location, no alias. The existing item's recorded name and
source stay whatever they were at first ingestion.

The practical consequence, stated plainly: if you rename `lease.pdf` → `lease-2024.pdf`
in a watched directory and re-run `dsc`, Docspell keeps the derived work (it recognises
the checksum) and **silently never learns the new name**. `kb` treats that same
observation as a `DocumentRenamed` event and appends a location. Docspell treats it as
garbage to drop. Same checksum, opposite conclusion — because Docspell has nowhere to
put the answer.

Note also the retry guard at `DuplicateCheck.scala:49-51`: dedup is skipped when
`retries != 0`, so a retried job can produce the duplicate it would otherwise have
suppressed.

### C. Sync

**C1. No cursor.** `dsc upload --poll` re-traverses the whole tree on an interval and
relies on the checksum gate to suppress re-uploads. That is a full scan plus a dedup
filter, not an incremental cursor, and there is no server-side state describing "what I
last saw at this source".

**C2. Post-ingest source changes: invisible.** Nothing holds a reference to the external
file. If the bytes change, the next poll uploads it as a **new, unrelated item** (new
checksum ⇒ no dupe hit ⇒ new `itemid`), with no link to the previous one. That is worse
than the rename case: renames silently collapse, edits silently fork.

**C3. Source deletions: not modelled.** There is a `FileIntegrityCheckArgs` task
(`modules/common/src/main/scala/docspell/common/FileIntegrityCheckArgs.scala`) which
verifies Docspell's *own* stored bytes against `filemeta.checksum` — the same internal
scope as paperless's sanity checker.

### D. History

**D1. Location history: none.** No path or source-location concept at all.

**D2. Content version history: none — but the original is preserved immutably, which is
the better half of the idea.**
`modules/store/src/main/scala/docspell/store/records/RAttachmentSource.scala:18-24`:

```scala
/** The origin file of an attachment. The `id` is shared with the attachment, to create a ... */
case class RAttachmentSource(id: Ident, fileId: FileKey, name: Option[String], created: Timestamp)
```

So each attachment has two byte streams: the converted/derived one (the PDF Docspell
shows you) and the untouched original. `ReProcessItem`
(`modules/joex/src/main/scala/docspell/joex/process/ReProcessItem.scala:74-80`) loads
`RAttachmentSource` and, per its own comment, *"copy the original files over to
attachments to run the default processing task"* — i.e. reprocessing rewinds to the
pristine original rather than re-deriving from a derived artifact. That is a genuinely
important design lesson (§G3). What it is *not* is version history: there is one
original per attachment forever, and no chain of successive contents.

**D3. Tombstones:** soft delete + scheduled purge (B4).

**D4. Audit log: weak.** `item` carries `created` / `updated` timestamps
(`V1.0.0__initial_database.sql:124-125`) and the job/joblog tables (`:170`, `:189`) give
a durable record of *processing*, which is more than most have. But there is no
field-level change log with an actor — nothing equivalent to paperless's auditlog. This
is Docspell's clearest weakness relative to Paperless-ngx.

### E. Architecture

**E1. Derived work is tied to the attachment row, keyed by attachment id — not by
content hash.**
`V1.0.0__initial_database.sql:143-149`:

```sql
CREATE TABLE "attachmentmeta" (
  "attachid" varchar(254) not null primary key,
  "content" text, "nerlabels" text, "itemproposals" text,
  foreign key ("attachid") references "attachment"("attachid")
);
```

Extracted text, NER labels and metadata proposals hang off `attachid`. Same for
previews/thumbnails (`V1.10.0__attachment_preview.sql`) and page counts
(`V1.11.0__pdf_pages.sql`). The checksum on `filemeta` is a *lookup* used by
`DuplicateCheck` and the integrity task — not an addressing scheme for derived
artifacts. So Docspell answers "is this content new?" but cannot answer "give me the
OCR for this content", which is what makes reuse-across-locations impossible.

Where Docspell is genuinely ahead: it separates **original bytes / converted bytes /
extracted metadata** into three records, so a conversion-pipeline upgrade can rebuild
from the original. `kb`'s Content Object model generalises this by making the hash the
key; Docspell has the layering without the addressing.

**E2. Enrichment is pluggable, out-of-tree, and the best extension story in the
category.** `modules/addonlib/` — a real addon system: `AddonArchive`, `AddonExecutor`,
`AddonMeta`, `AddonRef`, `AddonResult`, `RunnerType` (`docker` / `nix-flake` / trivial),
`Middleware`, and typed triggers in
`modules/addonlib/src/main/scala/docspell/addons/AddonTriggerType.scala:20-39`:

```
final-process-item · final-reprocess-item · scheduled · existing-item
```

Addons are external archives (URL/git) executed in a sandbox, receiving item data and
returning structured results. Compared to `kb`'s processor DAG the gaps are: the
triggers are lifecycle hooks rather than dependency-declaring nodes (no DAG, no
`depends_on`), and results attach to the item — so an addon's expensive output is not
content-addressed or reusable either. Compared to Paperless-ngx's hardcoded plugin list
it is far better. This is the design in the category most worth reading before
finalising our processor interface.

**E3. Stack.** Scala 3 / cats-effect / fs2 / doobie / http4s, Elm frontend
(`modules/webapp`), split into `restserver` and `joex` (job executor) nodes — a real
distributed-worker design, with pub/sub (`modules/pubsub`), Flyway migrations, Solr or
PostgreSQL full-text (`modules/fts-solr`, `modules/fts-psql`), Docker/nix deployment.
Heavier to run and to contribute to than the Python entrants; better factored than all
of them.

### F. Practicalities

**F1.** AGPL-3.0-or-later. 46 contributors, but overwhelmingly one author (Eike K.).
Stable releases: v0.41.0 (2024-01), v0.42.0 (2024-08), v0.43.0 (2025-03) — then nothing
stable in 17 months, with `nightly` rolling. Open issues 229. Read that as: sound
codebase, real bus-factor risk, do not depend on a roadmap.

**F2. Scale:** no authoritative published figure found. *Unverified.* The architecture
(Postgres + Solr + horizontally scalable joex nodes) is built for more than the Python
entrants, but the evidence is design, not deployment reports.

**F3.** Issue-tracker keyword counts were not retrievable at comparable fidelity to the
Paperless-ngx table (Docspell's tracker is small and uses different vocabulary); the
source-level findings above are stronger evidence than issue counts would be. Marked as
partially unverified rather than padded.

### Verdict on Docspell

Not a substitute — no external sources, no cursor, no location history, edits fork into
unrelated items. But it is the **most valuable read** of the five: `RAttachmentSource`
(never reprocess from a derived artifact), the addon system, and `DuplicateCheck` as a
worked example of what checksum knowledge buys you when you have nowhere to record the
answer.

---

## 3. Mayan EDMS

Canonical home is **GitLab**, not GitHub: `gitlab.com/mayan-edms/mayan-edms` (project created
2015-08-08); the GitHub repo `mayan-edms/Mayan-EDMS` self-describes as *"mirror, no pull
request or issues"*. See F1 for the licensing history, which does not run in the
direction usually assumed.

The most feature-complete DMS of the five — and the most aggressively custodial.

### A. Ownership model — owns twice over, and deletes your original as its bookkeeping

**A1. Ingests and owns; the stored name is a UUID with no relation to the source.**
`mayan/apps/documents/models/document_file_models.py:72-75`:

```python
file = models.FileField(
    storage=DefinedStorageLazy(name=STORAGE_NAME_DOCUMENT_FILES),
    upload_to=upload_to, verbose_name=_(message='File')
)
```

The default filename generator is `UUIDDocumentFilenameGenerator` (`default = True`),
which discards the original name entirely — `mayan/apps/documents/classes.py:74-86`
returns `str(uuid.uuid4())`. Bytes are copied **twice**: every ingest path first
materialises a `SharedUploadedFile` (`mayan/apps/source_stored_files/source_backend_actions/mixins.py:282-293`),
then the document file copies from there into document storage. `DocumentFile` fields
are `file, filename, mimetype, encoding, checksum, size`
(`document_file_models.py:56-104`) — **no path, no URI, no external reference field
exists anywhere on the model.**

**A2. Many sources, all destructive. Not federation.** Mayan has the richest source
model in the category (~13 `source_*` apps), and you can configure arbitrarily many
`Source` rows each with its own celery-beat schedule
(`mayan/apps/source_periodic/source_backends/mixins.py:116-139`). But every unattended
source is a *destructive-move ingest pipeline*; there is no read-only mode.

| Source | Backend | Fate of the original |
|---|---|---|
| Watch folder | `source_watch_folders/source_backends.py:21-28` | **always deleted**, no opt-out |
| Watch storage (any django-storages backend, incl. S3) | `source_watch_storages/source_backends.py:21-28` | **always deleted** |
| Staging folder / storage | `source_staging_folders/source_backends.py:22-29` | deleted only if `delete_after_upload`; otherwise left |
| POP3 | `source_emails/source_backends/pop3_source_backends.py:97-99` | `server.dele(...)` — deleted |
| IMAP | `imap_source_backends.py:169-201` | `\Deleted` store command + optional `COPY`, then `expunge()` (`execute_expunge` default `True`) |
| SANE scanner / web form | `source_sane_scanners/`, `source_web_forms/` | no server-side original |

The watch-folder delete is **not a checkbox**. `delete_after_upload` lives on
`SourceBackendMixinStoredFileUploadBase`, mixed in only via
`SourceBackendMixinStoredFileInteractive`; watch folders use
`SourceBackendMixinStoredFileInteractiveNot`
(`source_stored_files/source_backends/stored_file_source_mixins.py:68-84`), which does
not add the field. Cleanup is hardcoded instead —
`source_stored_files/source_backend_actions/mixins.py:394-408`:

```python
def convert_dry_run_to_file_cleanup(self, dry_run):
    if dry_run is True:   return False
    elif dry_run is False: return True
    elif dry_run is None:  return True
```

**A2 bonus finding, unadvertised and worth knowing: a watch folder ingests exactly one
randomly-chosen file per interval tick.**
`stored_file_source_mixins.py:72-84`:

```python
def get_file_identifier(self):
    file_list_generator = list(self.get_stored_file_list())
    if file_list_generator:
        choice = random.choice(seq=file_list_generator)
```

One `file_identifier` per action (`source_backend_actions/mixins.py:208-267,375-381`),
default interval 600 s (`source_periodic/source_backends/literals.py:1`) ⇒ **6 files per
hour, in random order**, with the whole directory re-enumerated every tick. Not a
mechanism you could point at a real corpus.

**A3. No inbound WebDAV / Dropbox / SharePoint / OneDrive / Nextcloud.** A repo-wide
grep for those terms over `mayan/apps/` returns **0 hits**. S3 appears in two roles,
both ownership:

1. Mayan's *own* storage — `django-storages`, `boto3`, `google-cloud-storage`
   (`setup.py:73,86,101`), via `DOCUMENTS_FILE_STORAGE_BACKEND`. Mayan writes
   UUID-named blobs there.
2. The watch-storage/staging-storage source — arbitrary `storage_backend` dotted path
   plus YAML args (`source_stored_files/source_backends/storage_backend_source_mixins.py:24-158`).
   This *is* an inbound S3 poller, but listing is a **flat, non-recursive
   `listdir('')`** (`:145`), and watch-storage then **deletes the S3 object**.

The only "external" surface that leaves originals alone is `apps/mirroring/` — a
read-only FUSE mount exposing cabinets as a filesystem (`fusepy`,
`mayan/apps/mirroring/filesystems.py:7`). That is export, not ingest.

### B. Identity

**B1. A 32-bit autoincrement PK, and the UUID field is decorative.**
`mayan/settings/base.py:335` — `DEFAULT_AUTO_FIELD = 'django.db.models.AutoField'`, i.e.
32-bit, not `BigAutoField`: a ~2.1 B row ceiling on documents, files, pages *and*
events. A `uuid` field exists (`document_models.py:46-51`) whose docstring claims *"No
two documents can ever have the same UUID"* — **with no `unique=True` and no unique
index**, confirmed against `documents/migrations/0032_auto_20160315_0537.py:13` and
`0041_auto_20170823_1855.py:15`. Every URL and API route keys on the integer pk
(`document_models.py:145`). Derived "UUIDs" are string concatenations:
`DocumentFile.uuid` = `'{document.uuid}-{pk}'`
(`document_file_model_mixins.py:509-511`).

**B2. Rename (label change): identity stable, and nothing else is.** `label` is a plain
mutable `CharField` (`document_models.py:57-65`); `save()` does nothing
storage-related, so under the `original` filename generator the on-disk name silently
diverges from the label after the first rename. No field diff is captured — only a
coarse post-save `event_document_edited` (`mayan/apps/documents/handlers.py:48-66`). A
source-side rename before ingestion is invisible, as everywhere else in this category.

**B3. Move (cabinet change): identity stable; there is no location to move.** `Cabinet`
is an MPTT tree with `documents = ManyToManyField(to=Document)`
(`mayan/apps/cabinets/models.py:24-44`) — a document is in many cabinets at once, so
"move" is add + remove (`:59-77`). Index membership is worse: `IndexInstanceNode.documents`
is an M2M recomputed from templates
(`document_indexing/models/index_instance_models.py:65`) and
`document_indexing/events.py` defines only two event types (template created/edited),
so **index membership changes are not audited at all**.

**B4. Trash → restore: a boolean flag on the same row; identity survives exactly.**
`Document.in_trash` + `trashed_date_time` (`document_models.py:81-91`);
`TrashedDocument` is `proxy = True` over `Document`
(`documents/models/trashed_document_models.py:9-13`). `delete()` sets `in_trash=True`
(`document_models.py:118-131`); restore clears it
(`trashed_document_model_mixins.py:36-47`). pk and uuid preserved. Hard delete
(`delete(to_trash=False)`, `:132-141`) removes every `DocumentFile` and its bytes and
then the row — **no tombstone, no retained checksum, no dangling identifier**; the only
residue is an actstream event whose *target is the DocumentType*. Auto-purge windows are
per document type (`document_type_models.py:64-83`).

**B5. Duplicate detection: post-hoc reporting only; derived work is never shared.**
`mayan/apps/duplicates/duplicate_backends.py:8-28`:

```python
class DuplicateBackendFileChecksum(DuplicateBackend):
    label = _(message='Exact document file checksum')
    def process(self, document):
        return Document.objects.annotate(max_timestamp=Max('files__timestamp')).filter(
            files__timestamp=F('max_timestamp'),
            files__checksum=document.file_latest.checksum
        ).exclude(pk=document.pk)
```

Plus a `DuplicateBackendLabel` (exact label match, `:31-40`), results stored in a join
table (`duplicates/models.py:28-48`). **There is no checksum check anywhere in the
ingest path** — `grep -rn "checksum" mayan/apps/sources/` returns nothing. Both copies
are stored in full and both are OCR'd independently; the `duplicates` app then reports
the redundancy after you have paid for it. Live bug: [#988 *"Using Quick Labels causes
duplicates to be detected (Duplicate backend: Exact document label)"*](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/988),
open.

### C. Sync — none, and the delete *is* the cursor

Every tick re-enumerates from scratch: `path.glob('*')` / `rglob('*')`
(`filesystem_source_mixins.py:86-121`) or `listdir('')`
(`storage_backend_source_mixins.py:135-151`). There is no persisted record of what was
seen — and Mayan **used to have one and removed it**:
`mayan/apps/sources/migrations/0025_delete_sourcelog.py` deletes the `SourceLog` model.
What survives is `DocumentFileSourceMetadata(document_file, key, value)`
(`mayan/apps/sources/models.py:16-41`) — provenance on the *result*, not a source-side
cursor.

So "already processed" is encoded as "no longer exists in the source". The consequences
follow mechanically:

- If the delete fails (permissions, S3 policy), the file is re-ingested next tick as a
  **brand-new Document with a new pk and uuid** — no checksum guard stops it. Real
  instance: [#1156 *"Docker v4.5.2: Staging files not getting deleted in physical
  folder"*](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1156).
- Staging folder with `delete_after_upload` off: the file is re-listed forever, and
  editing it in place produces an unrelated new document, never a new version.
- Nothing ever re-reads or re-checksums stored bytes on a schedule. No drift detection.
- `mayan/apps/sources/tasks.py:40-41` states the non-idempotency outright: *"This task
  is not be retried because it runs on a schedule. Retrying the task can cause the same
  source file to be uploaded twice."*

### D. History — the version model is the best in the category; the audit log is the worst

**D1. Path/location history: none.** No location table, no path column, no move log.
Cabinet churn is recoverable only by replaying prunable actstream events; index
membership is not logged at all.

**D2. Version history — and the Mayan 4.x `DocumentFile` / `DocumentVersion` split is
the single most valuable idea in this whole survey.** Introduced in 4.0
(`mayan/apps/documents/docs/files.txt:5`):

- **`DocumentFile`** — an immutable uploaded blob. FK to `Document`,
  `related_name='files'` (`document_file_models.py:56-59`), carrying
  `checksum`/`size`/`mimetype`. The docs state the invariant: *"The uploaded files are
  never modified"* (`files.txt:28-30`). `Document.file_latest` is a `OneToOneField`
  pointer (`document_models.py:40-45`).
- **`DocumentVersion`** — *not a blob*. A **page mapping**: FK to `Document`,
  `related_name='versions'`, plus a boolean `active`
  (`document_version_models.py:23-47`), with `Document.version_active` as a
  `OneToOneField` (`document_models.py:99-104`). Its pages are generic pointers —
  `DocumentVersionPage(content_type, object_id, content_object)`
  (`document_version_page_models.py:44-54`), normally aimed at `DocumentFilePage`.

So a *version* is a non-destructive re-ordering/subsetting of pages drawn from **any** of
the document's files, and `active` lets you roll back which assembly is canonical.
Rotation and cropping are `LayerTransformation` rows, never byte rewrites
(`converter/models.py:135-193`). Read §G3 — this decomposition is something our
`DocumentVersion` currently conflates.

Caveat that matters for federation: only *interactive* sources can add a new **file** to
an existing document. `files.txt:39-40` — *"Only the interactive document sources (`Web`
and `Staging folders`) are available to upload new document files."* A watch folder
always creates a new *document*, never v2 of an existing one
(`source_periodic/source_backend_actions/periodic_actions.py:28-41`).

**D3. Tombstones:** soft-delete flag, restorable, nothing left after purge (B4).

**D4. Audit log: an activity feed with a built-in shredder.**
`django-activity-stream==2.0.0` (`setup.py:79`), imported directly at
`mayan/apps/events/models.py:7`. An `Action` row is (actor, verb, target, action_object,
timestamp) — **no before/after field values**, so "what was this document called last
month?" and "which cabinet was it in?" are unanswerable. And the log is *designed* to be
destroyed: `EventLogPruneBackend` / `EventLogPruneBackendLatest` ("keep the last N
events in the entire log"), `mayan/apps/events/event_prune_backends.py:14-40`, wired to
`EVENTS_EVENT_PRUNE_BACKEND`. Compare Paperless-ngx's field-level `django-auditlog`
(§1.D4), which is strictly better.

### E. Architecture

**E1. Derived work is keyed to the row, never to content. Upload the same PDF twice →
OCR runs twice.**

| Artifact | Key | Evidence |
|---|---|---|
| OCR text | `OneToOneField(DocumentVersionPage)` | `mayan/apps/ocr/models.py:43-52` |
| Extracted text | `OneToOneField(DocumentFilePage)` | `mayan/apps/document_parsing/models.py:15-19` |
| File metadata (EXIF, PDF, ClamAV, OpenAI, Ollama) | `FK(DocumentFile)`, `unique_together=('driver','document_file')` | `mayan/apps/file_metadata/models.py:22-38` |
| Page images / thumbnails | cache partition named per-row (`'file-{uuid}'`) | `document_file_model_mixins.py:229-233`, `document_file_page_model_mixins.py:26-30` |

And the decisive negative result: `grep -rn "checksum"` across `mayan/apps/ocr/`,
`file_metadata/`, `document_parsing/`, `converter/`, `file_caching/` (excluding
locale/tests) returns **no output**. **Not one derived-content app in the codebase ever
looks at the checksum.**

Ingesting the same PDF twice therefore costs: two byte copies, two SHA-256 introspection
passes, two full renders to page images, two complete Tesseract runs
(`ocr/tasks.py:15-43` fans a celery chord over every version page, and
`ocr/handlers.py:21-24` fires on every new version with no content check), two
file-metadata driver runs *including the paid OpenAI/Ollama drivers*, and two sets of
cached images. The `file_caching` app looks content-addressed but is not: partitions are
named from row pks, and the cache *filename* hashes the **transformation list**, not the
source bytes (`document_file_page_model_mixins.py:41-47`).

**E2. Extension interface: an excellent in-process Django plugin system, with a
governance catch.** An app-module autoloader
(`mayan/apps/common/class_mixins.py:9-49`, `AppsModuleLoaderMixin.load_modules()`) plus
a self-registering metaclass (`mayan/apps/backends/classes.py:15-59`,
`BackendMetaclass`) give **25+ distinct registration points**: `source_backends`,
`storages`, `duplicate_backends`, `drivers` (file metadata),
`document_version_modifications`, `workflow_actions`, `credential_backends`,
`metadata_parsers`, `search`, `events`, `permissions`, `queues`, `quota_backends`, and
more. Add-ons load via `COMMON_EXTRA_APPS` (`mayan/apps/common/settings.py:26-52`), and
each backend declares its own config form (`get_form_fields` /
`get_form_fieldsets`) so new backends get admin UI for free. That last touch is good
design and worth copying.

The catch is threefold: it is **in-process Python inside Django** (co-deployed,
co-versioned against ~60 hard-pinned `==` deps, sharing the DB); there is no
webhook/sidecar/event-bus surface for enrichment; and upstream will not carry your code
— `CONTRIBUTING.md` states *"We can't accept merge request that customize it in some
way based on your own preferences or needs"* and requires a signed **Contributor
Assignment Agreement** (copyright assignment).

**E3. Stack.** Django 5.2 + DRF + Celery + celery-beat, gunicorn/gevent, MPTT,
django-activity-stream, Whoosh **or** Elasticsearch 9.x, Pillow/CairoSVG/pypdf plus
shelled-out tools, Tesseract, python-gnupg, fusepy, boto3/django-storages, optional
OpenAI/Ollama file-metadata drivers. **91 apps** under `mayan/apps/`. Deployment
(`docker/docker-compose.yml`): traefik, postgresql + backup, rabbitmq, redis,
elasticsearch, `frontend`, `cabinet_mirror`, `index_mirror`, and **five named celery
workers** `worker_a`..`worker_e` plus `worker_custom_queue` at differing nice levels
(`mayan/apps/task_manager/workers.py:18-56`). ~8-10 containers minimum. Not a small
footprint.

### F. Practicalities

**F1. Licensing — the direction is the opposite of what is usually assumed. It went
Apache 2.0 → GPL 2.0, not the reverse.**

- **Current, in-repo:** `LICENSE` is **GPL v2.0 only**, `Copyright (C) 2026 Roberto
  Rosario`. `docs/chapters/license.txt`: *"Mayan EDMS is distributed under the GPL 2.0
  License."* PyPI classifier `GPL-2.0-only`.
- **The switch is pinned in the changelog:** `HISTORY.rst:2671` — **"Switch from Apache
  2.0 to GPL 2.0 license."** — inside the **4.6** entry, and `HISTORY.rst:2532` dates
  4.6 to **2024-01-11**.
- The earlier move *off* GPL was announced at
  [mayan-edms.com/post/new-license/](https://www.mayan-edms.com/post/new-license/)
  (the page 403s to automated fetch; content per search index), explicitly to allow
  *inclusion into any commercial product without the product itself having to be
  offered as open source*. Net trajectory: **GPL → Apache 2.0 → back to GPL 2.0 in
  Jan 2024.** Anyone who built on the Apache-era code is now on a divergent-license
  base going forward.
- **No Enterprise Edition exists in this repo** — zero license-gated code, no paid-build
  feature flags. `docs/chapters/faq.txt` says the commercial partnership program *"was
  retired"*. Third-party review sites cite a ~$1,200/yr "Professional Edition"
  ([FinancesOnline](https://reviews.financesonline.com/p/mayan-edms/),
  [CompareCamp](https://comparecamp.com/mayan-edms-pricing-pros-cons-features/)) —
  **unverified against any first-party source; treat as unconfirmed.**
- `TRADEMARK_POLICY.md` reserves "Mayan EDMS" and its logos to Roberto Rosario and
  forbids derivative product names, use in domains/company names, and anything implying
  official hosting. GPL 2.0 lets you fork the code; you may not carry the name.

**F2. High release cadence, bus factor ≈ 1, and a public branch that lags the release.**
Latest release **4.12, 2026-08-17** (PyPI JSON API); **298 releases** total, with
genuine LTS-style parallel backporting across 4.6.x/4.7.x/4.9.x/4.10.x/4.11.x. But the
public GitLab default branch is at `4.11.5` / 2026-07-16 — **~a month of 4.12 work is
not in the public branch**. Contributors on the default branch (GitLab API, `x-total: 5`):
Roberto Rosario **1941**, "Mayan EDMS Maintainers" 52, then 3, 2, 2. Of the 71 commits
since 2026-05-01, **100% are the core author or his maintainer alias**. ~680 stars.
Read that as: disciplined release engineering, single-maintainer project, copyright
assignment required to contribute.

**F3. Scale evidence:** no first-party figure found; *unverified*. The 32-bit
`AutoField` is a hard structural ceiling.

**F3 (tracker).** GitLab work items:

| Query | Result |
|---|---|
| "index in place" / external read-only indexing | **zero results — the concept does not exist in the tracker** |
| S3 (all closest hits are about *its own* storage) | [#1126](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1126), [#264](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/264), [#876](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/876), [#1181](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1181), [#1016](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1016) (open) |
| duplicate | [#988](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/988) (open, label false positives), [#1170](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1170) (open), [#895](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/895) (closed) |
| watch/staging folder | [#1156](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1156) — staging files not deleted, i.e. the delete-as-cursor design failing; [#1182](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1182), [#1184](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1184), [#1114](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1114) (open) |
| "re-OCR" | **zero issues.** Nearest: [#1151](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1151) *"Embed OCR back into a document file"* (open). **Nobody has filed "don't re-OCR identical bytes."** |
| rename / move | **no issue about rename or move semantics at all**; hits are code refactors |

### Verdict on Mayan EDMS

A **custodial repository**, not a federating index — and the one product here where the
ingestion model is actively hostile to leaving a source intact: it copies bytes twice,
renames them to opaque UUIDs, and deletes your original *as the mechanism for
remembering it already ran*. `sources/tasks.py:40` admits in a comment that the pipeline
is not idempotent.

Genuine strengths to learn from: the `DocumentFile`/`DocumentVersion` split (§G3), the
backend/loader plugin system with self-describing config forms, trash as a reversible
flag that preserves identity exactly, and release discipline across five parallel
series.

---

## 4. Papermerge

Apache-2.0 (`LICENSE`, "Copyright Eugen Ciur"). Read at `papermerge-core@4a69d09`,
`pyproject.toml` version **3.6.0**, changelog *"3.6 — not yet released"*. Last actual
release **3.5.3, 2025-08-18**; last commit of any kind **2026-03-21**.

The FastAPI rewrite is clean and modern. The identity model is the weakest of the five.

### A. Ownership model — ingests and owns; the store is UUID-sharded

**A1. Owns, at a path derived from a freshly minted UUID.**
`papermerge/core/pathlib.py:56-78`:

```python
def docver_path(uuid, file_name) -> Path:
    uuid_str = str(uuid)
    return Path(const.DOCVERS, uuid_str[0:2], uuid_str[2:4], uuid_str, file_name)
```

`DocumentVersion.file_path` is a *derived property*, not a stored pointer
(`papermerge/core/features/document/db/orm.py:121-123`). Bytes land via
`papermerge/storage/backends/local.py:23-47`. There is **no `path`, `source_uri`,
`external_id`, or `source_id` column on any of the 25 tables** (full inventory from
`grep __tablename__`: nodes, folders, documents, document_versions, pages,
document_types, custom_fields, custom_field_values, document_search_index, tags, users,
groups, roles, permissions, ownerships, shared_nodes, api_tokens, preferences,
audit_log, …). Nothing resembling a source, connector, mount, or remote.

**A2. Federation is structurally impossible, twice over.** `storage_backend` is a
**single global scalar** — `papermerge/core/config.py:24`:

```python
storage_backend: StorageBackend = StorageBackend.LOCAL
```

one `bucket_name` (`:35`), one `prefix` (`:40`), resolved by an if/elif at boot. Not a
list, not a registry, not per-user. And the `StorageBackend` ABC
(`papermerge/storage/base.py:52-70`) is `sign_url`, `doc_thumbnail_signed_url`,
`page_image_jpg_signed_url`, `doc_ver_signed_url`, `upload_file` — **no `list`, `walk`,
`scan`, or `stat`.** It cannot enumerate an external tree even in principle. A grep over
all `.py/.yml/.md/.toml` for `imap|dropbox|sharepoint|onedrive|webdav|nextcloud|smb|watch.?folder|consume|inotify|connector|external.?stor|in.?place`
returns **exactly one hit**, a historical changelog line (`changelog.md:315`).

**A3. IMAP and the watch folder existed in 1.x/2.x and were deleted in 3.x.**
`find . -name importers -o -name '*imap*'` → nothing. The only ingest path in 3.6 is
`POST /documents/upload` (`document/router.py:159-170`), so the client owns the original
and Papermerge never touches it — non-destructive by omission rather than by design. The
2.x-era shape is worth noting because it is what this ownership model produces:
[#233 *"IMAP Consumption — Mails imported multiple times and not marked as read or
deleted"*](https://github.com/ciur/papermerge/issues/233) and
[papermerge-core#104 *"PM 2.0 infinity loop multiplication of files pushed via
import-Folder"*](https://github.com/papermerge/papermerge-core/issues/104) — no
idempotency, exactly as B5 predicts.

### B. Identity

**B1. UUIDs — verified**, with a latent bug. `nodes/db/orm.py:16`:

```python
id: Mapped[UUID] = mapped_column(primary_key=True, insert_default=uuid.uuid4())
```

Note the **call parentheses**: `uuid4()` is evaluated once at class-definition time,
binding one constant default rather than the callable. `Folder` (`:53`) and `Document`
(`document/db/orm.py:24`) get it right. Masked in practice because routers pass ids
explicitly — a latent PK-collision bug in the base class.

**B2. The rename test fails, provably.** Identity is minted, never derived —
`document/router.py:~225`: `doc_id = document_id if document_id is not None else
uuid.uuid4()`. The only trace of the source name is a free-text label
(`Node.title`, `String(200)`, defaulted from `file.filename`) and a nullable
`DocumentVersion.file_name`. No content identity is computed at all (B5). Re-uploading a
renamed file yields a wholly unrelated document.
[ciur/papermerge#576 *"Add support for tracking original/physical document"*](https://github.com/ciur/papermerge/issues/576)
— closed, unimplemented.

**B3. Move — internal moves are free and lossless; external moves are invisible.**
Internal move is one `parent_id` UPDATE plus ownership re-stamping
(`nodes/db/api.py:791-820`). **Everything survives**: document UUID, versions, pages,
OCR artifacts, tags, custom fields — precisely *because* storage paths key on
`DocumentVersion.id` and `Page.id` and never on the tree path. This is the one genuinely
good property in the design, and it is the same insight Paperless-ngx applies to its own
filesystem (§1.A1). Users keep asking for the opposite and are rightly refused:
[#526](https://github.com/ciur/papermerge/issues/526),
[#398](https://github.com/ciur/papermerge/issues/398) (both open).

There is no path/location history table (`grep path_history|previous_path|old_path` →
zero non-test hits).

**B4. Delete is a hard SQL DELETE with no trash — and on the default backend it leaks
bytes.** `nodes/db/api.py:758-789` issues a real `delete(orm.Node)` cascading to
documents/versions/pages via `ondelete="CASCADE"`. No tombstone, no restore endpoint, no
trash node, no `trash` string in the frontend.

The soft-delete scaffolding **exists and is deliberately unwired for content**:
`AuditColumns` (`papermerge/core/db/audit_cols.py:23-30`) gives every `Node`
`deleted_at`/`deleted_by`/`archived_at`/`archived_by`, and read queries filter it
(`nodes/db/api.py:230`) — but nothing ever *sets* it on a node or document. `roles`, by
contrast, has working soft delete plus a restore endpoint (`roles/router.py:263-302`).
So the capability was built and not applied here.

And the byte leak — `nodes/events.py:14-24`:

```python
@if_redis_present
def delete_documents_s3_data(data: DeleteDocumentsData):
    if settings.storage_backend == types.StorageBackend.LOCAL.value:
        logger.debug("Nothing to do for local storage")
        return
```

`grep 'os.remove|shutil.rmtree|unlink()'` over `papermerge/` excluding tests → **zero
hits**. On the default LOCAL backend, deleting a document destroys the rows and leaves
every byte on disk permanently — docver PDFs, `page.txt`/`page.svg`/`page.hocr`,
previews, thumbnails — unreachable (the addressing UUIDs are gone) and unreclaimable.
`@if_redis_present` means the S3 path is silently skipped too if Redis is down.

**B5. No duplicate detection, and the near-miss is damning.** There are exactly two
content-hash-shaped columns (`document/db/orm.py:93-94`):

```python
checksum: Mapped[str] = mapped_column(nullable=True)
checksum_algorithm: Mapped[str] = mapped_column(nullable=True)
```

added by `alembic/versions/2973d27f1e0d__v3_6_0__0001__add_audit_columns.py:46-47` —
and **never written and never read.** `grep -rn 'checksum'` across all `.py/.ts/.tsx`
excluding alembic returns those two lines and nothing else: no INSERT, no filter, no
uniqueness constraint, no index. Dead columns shipped in an unreleased version. Every
other hash in the tree is unrelated (`sha256` for API tokens, `pbkdf2_sha256` for
passwords). The only guard against re-upload is title-uniqueness-within-folder
(`document/db/api.py:~497`), defeated by renaming.

### C. Sync — none, and no primitive on which to build it

No cursor/watermark/etag/delta column on any of the 25 tables. `papermerge/core/tasks.py`
is 26 lines with its only real task body **commented out** (`:12-21`). The Celery
vocabulary (`core/constants.py:15-30`) is entirely push-driven from user actions:
`process_upload`, `s3_worker_*`, `worker_ocr_document`, `path_tmpl_move_document`. No
`scan`, `poll`, `sync`, or `reconcile` — and `StorageBackend` has no listing primitive
(A2), so a sync task would have nothing to call.

Post-ingest source change: undetectable, structurally. No source record, no hash, no
mechanism. The only automatic movement is the **path-template worker**
(`document/router.py:116-120`), which relocates documents *within Papermerge's own tree*
from their metadata — internal filing automation, not sync.

### D. History

**D1. No path/location history.** A move overwrites `parent_id`
(`nodes/db/api.py:805`). Partial mitigation in 3.6: the audit trigger captures
`old_values`/`new_values` JSONB per UPDATE, so a `parent_id` change is recoverable *by
replay* — a generic row-diff journal, not a queryable location history.

**D2. Versioning — distinctive, and the most consequential finding here.** v1 is created
eagerly at upload (`document/db/api.py:522-537`), with real lineage fields new in 3.6
(`document/db/orm.py:105-115`):

```python
is_original: Mapped[bool] = mapped_column(default=False)
source_version_id: Mapped[UUID] = mapped_column(
    ForeignKey("document_versions.id", ondelete="SET NULL"), nullable=True)
creation_reason: Mapped[str] = mapped_column(default="upload", nullable=False)
# Possible values: "upload", "conversion", "page_edit", "merge"
```

But **a version bump mints a new docver UUID *and a whole new set of Page UUIDs***
(`document/db/api.py:555-593`):

```python
db_new_doc_ver = orm.DocumentVersion(document_id=doc_id, number=last_ver.number + 1, ...)
for page_number in range(1, new_page_count + 1):
    db_page = orm.Page(document_version=db_new_doc_ver, number=page_number, ...)
```

and page operations bump the version. `page_mngm/db/api.py:67-116`, whose docstring says
it outright — *"create new document version / copy to new document version only
selected pages"* — with `version_bump` called from **8 sites** (`:99, 297, 388, 549,
608, 661`) covering move/extract/copy-without-pages; rotation folded in via
`PageAndRotOp.angle`. OCR does the same in the external worker
(`papermerge/ocr-worker`, `ocrworker/tasks.py`): `target_docver_uuid = uuid.uuid4()`,
`target_page_uuids = [uuid.uuid4() for _ in range(len(pages))]`.

Versions are never pruned: `grep 'delete(orm.DocumentVersion'` excluding tests →
**zero hits**. No retention policy, no keep-last-N. **Storage grows with editing
activity, not corpus size** — and on LOCAL nothing is reclaimed even on delete (B4).

**D3.** Hard delete, no tombstone, unwired soft-delete columns, orphaned bytes (B4).

**D4. Audit log — the flagship 3.6 feature and the best-engineered part of the
codebase.** Two layers: per-row `AuditColumns`, plus a universal Postgres
**trigger-driven** table `audit_log` (`features/audit/db/orm.py:13-60`) with
`table_name`, `record_id`, `operation`, `user_id`, `username`, `session_id`,
`user_agent`, and `old_values` / `new_values` / `changed_fields` **JSONB**, four indexes
including `(table_name, record_id)`. Installed by
`alembic/versions/93c83c34d446__v3_6_0__0004__add_audit_triggers.py` executing
`AFTER INSERT OR UPDATE OR DELETE … FOR EACH ROW EXECUTE FUNCTION
audit_trigger_function()` on `nodes` and ~9 more tables. Because it is at the trigger
level it **cannot be bypassed by raw SQL from the app** — a strictly stronger guarantee
than Paperless-ngx's ORM-level auditlog or Mayan's actstream. Read API `GET /audit/`.
Caveat: it is a row-diff journal (no content lineage, no path history), and 3.6 is
unreleased.

### E. Architecture

**E1. Derived work is keyed by mutable row UUID, so ordinary editing destroys it.** This
is the crux, and Papermerge is the worst case in the survey.

| Artifact | Function (`core/pathlib.py`) | Key |
|---|---|---|
| OCR text | `page_txt_path` (`:112-115`) | **Page.id** |
| OCR SVG overlay | `page_svg_path` (`:118-121`) | **Page.id** |
| hOCR | `page_hocr_path` (`:138-141`) | **Page.id** |
| Page preview JPG | `page_preview_jpg_path` (`:124-128`) | **Page.id** |
| Doc thumbnail | `thumbnail_path` (`:29-44`) | **Document.id** |
| The PDF | `docver_path` (`:56-68`) | **DocumentVersion.id** |

Compose that with D2:

> Rotate one page in a 200-page document → `version_bump(page_count=200)` → 200 brand-new
> `Page` rows with 200 brand-new UUIDs → 200 new *empty* `ocr/pages/…` directories →
> the OCR text, SVG, hOCR and previews for **all 200 pages** are stranded at the old
> UUIDs and re-derived from scratch, including the 199 whose bytes did not change.

The identical-content case is not merely unoptimised, it is **unexpressible**: there is
no hash to key a cache on (B5), and the path function's only input is a row UUID.

**The mitigation that was attempted is non-functional code.**
`page_mngm/db/api.py:206-226` tries to copy OCR sideways between page UUIDs via
`get_storage_instance()`, but `papermerge/core/storage.py:13-14` is:

```python
def get_storage_instance():
    return None
```

and `grep -rn 'def copy_page'` across the repo → **zero definitions**. So
`storage_instance.copy_page(...)` is `None.copy_page(...)` → `AttributeError`, on a
function called from **6 sites** (`:326, 411, 554, 618, 693`). The sibling
`reuse_ocr_data_multi` (`core/utils/__init__.py:193-240`) references `PagePath` which is
**not imported** in that file → `NameError`, and calls `version.pages.all()` — a Django
ORM idiom on a SQLAlchemy `Mapped[list[...]]`. Un-migrated Django-era dead code.

**E1 bonus finding: full-text search does not search document text.**
`DocumentSearchIndex` (`features/search/db/orm.py:13-60`) has `title`,
`document_type_name`, `tags`, `custom_fields_text`, `search_vector` — **no page/OCR text
column**. The tsvector composition
(`features/search/db/sql/search_index_functions.sql:129-135`) is
`CONCAT_WS(' ', v_title_clean, v_document_type_name, tags, custom_fields)`.
`Page.text` and `DocumentVersion.text` exist (`document/db/orm.py:100, 136`) and OCR
populates them, but `grep 'Page.text|DocumentVersion.text'` in `features/search/` →
zero. The Xapian indexer repo `papermerge/i3-worker` and its search library
`papermerge/salinic` are both **archived**. So 3.6 traded a working content-search
backend for metadata-only Postgres FTS, while third-party writeups still advertise "OCR
and full-text search". **The 3.6 source does not support the content half of that
claim.**

**E2. No plugin API.** `grep -riE 'plugin|entry_point|hookspec|extension_point|register_hook'`
over `papermerge/` returns exactly one hit: `conftest.py:1 pytest_plugins`. No
`[project.entry-points]` in `pyproject.toml`. The only seam is substituting your own
Celery worker on a known task name (`core/constants.py:15-30`) — a message-bus
coincidence, with no contract, versioning, registration, or docs. `discover_routers`
(`app.py:37-41`) auto-mounts in-tree routers only.

**E3. Stack.** FastAPI + Uvicorn, SQLAlchemy 2.0 fully async (`AsyncSession`,
`asyncpg`), Alembic, **Postgres 17** and effectively Postgres-only (JSONB, TSVECTOR,
ARRAY, partial indexes, PL/pgSQL triggers; `nodes/db/api.py:770-776` carries an explicit
`sqlite_hack_stmt`), Celery + Redis, python-jose/passlib, React 19 + Mantine + Redux in
an in-repo TS monorepo, `requires-python = ">=3.13"`. Genuinely distributed: core plus
four worker repos (`ocr-worker`, `s3-worker`, `path-tmpl-worker`, and the archived
`i3-worker`).

**Architectural smell worth naming:** the storage path layout — the single most
load-bearing contract in the system — is **copy-pasted between repos** rather than
shared. `papermerge/core/pathlib.py` and `ocr-worker`'s `ocrworker/plib.py` define
byte-identical `page_path`, `docver_path`, `page_txt_path` etc. against independent
config objects. Any drift silently strands artifacts. (A direct argument for `kb` keeping
artifact addressing in one module that every processor must call.)

### F. Practicalities

**F1. Bus factor 1, and currently dormant.** Apache-2.0. Last release **3.5.3,
2025-08-18** (12 months ago); 3.6.0 sits in `pyproject.toml` with 13 `__v3_6_0__`
migrations written, changelog *"not yet released"*, no tag. Last commit anywhere
**2026-03-21** — five months of silence. Contributors (GitHub API): **ciur 1,741** of
~1,970 ≈ **88% of all commits, 96.5% of human commits**; dependabot 159;
github-actions 38; the eight other humans total 33. Monthly cadence 2025-12 → 2026-08:
67, 23, 9, 1, 0, 0, 0, 0, 0. The final commit is titled *"Remove noisy dependabot"*.
528 stars. Ecosystem decay: `papermerge-cli` last pushed 2024-02, `papermerge.js`
2023-01, `i3-worker`/`salinic`/`xapian-bindings`/`papermerge-ui` archived.

**F2. Scale: cannot be verified.** No project-published benchmarks or corpus sizes. Every
"scales to thousands" claim traces to marketing pages or AI-generated aggregators, one
of which cites an Elasticsearch index Papermerge has never used — treat as unsourced.
What the source implies: `max_file_size_mb` default **25** (`config.py:23`);
`LocalBackend.upload_file` does `content = await file.read()` — **whole file into RAM**,
size-checked *after* buffering (`local.py:35`); `rebuild_document_search_index`
(`search/db/api.py:895-960`) loads all document ids into a Python list and issues one
`SELECT upsert_document_search_index(:doc_id)` per document. Open and never closed:
[papermerge-core#16 *"GoBD compliance"*](https://github.com/papermerge/papermerge-core/issues/16).

**F3. Tracker.** "external storage", "dedup", "watch folder" → **effectively zero
relevant hits; nobody is asking**, which tells you the userbase self-selects for
copy-everything-in. The recurring never-resolved theme is storage layout:
[#526](https://github.com/ciur/papermerge/issues/526) and
[#398](https://github.com/ciur/papermerge/issues/398) (both open, "mirror the tree on
disk"), [#440](https://github.com/ciur/papermerge/issues/440) (open, `'FileSystemStorage'
object has no attribute '_s3copy'` during folder import). Identity/dedup:
[#576](https://github.com/ciur/papermerge/issues/576) (closed, unimplemented),
[#104](https://github.com/papermerge/papermerge-core/issues/104) (open, the dedup gap
manifest). Move/reprocess: [#669](https://github.com/ciur/papermerge/issues/669)
*"Search/OCR not working when files are moved to group folders 3.5.2"* (closed),
[#180](https://github.com/ciur/papermerge/issues/180) *"New action to reprocess
documents"* (closed).

### Verdict on Papermerge

An ingest-and-own vault with no source concept at any layer. Not a substitute, and the
gap is not a missing feature — closing it would require a new identity model. Two things
to take from it: the trigger-level audit log (§G3), and the confirmation that
**addressing derived work by a mutable row id is a correctness bug, not a performance
one** — the 200-page rotate case is the cleanest demonstration of P4 in the whole survey.

---

## 5. Teedy (sismics/docs)

GPL-2.0 (`COPYING`, verbatim GPL v2). Read at `ee17298` (2026-08-17). **Last release
v1.11, 2023-03-12** — 3 years 5 months stale. The maintenance numbers below are the
main finding.

### A. Ownership model — owns, and encrypts, which forecloses federation permanently

**A1. Ingests, owns, and encrypts per-user.**
`docs-core/src/main/java/com/sismics/docs/core/util/FileUtil.java:186-193`:

```java
String fileId = fileDao.create(file, userId);
Cipher cipher = EncryptionUtil.getEncryptionCipher(user.getPrivateKey());
Path path = DirectoryUtil.getStorageDirectory().resolve(file.getId());
try (InputStream inputStream = Files.newInputStream(unencryptedFile)) {
    Files.copy(new CipherInputStream(inputStream, cipher), path);
}
```

`File` (`docs-core/.../model/jpa/File.java:17-97`) has `id, documentId, userId, name,
mimeType, content, createDate, deleteDate, order, versionId, version, latestVersion,
size` — **no path, no URI, no source reference, no checksum**, confirmed against the
original DDL (`docs-core/src/main/resources/db/update/dbupdate-000-0.sql:4`). Storage is
local POSIX only (`DirectoryUtil.java:58-96`).

The per-user key is confirmed and is the decisive fact: `User.privateKey`
(`User.java:47-48`), generated at user creation (`UserDao.java:86`), derived with
`PBEKeySpec(privateKey, SALT, 2000, 256)` against a **hardcoded compile-time salt**
(`EncryptionUtil.java:30`) and `AES/CTR/NOPADDING` with no per-file IV stored
(`:105-115`). Consequences, in order:

1. **Every blob is bound to the uploading user's identity.** Both
   `FileProcessingAsyncListener.java:93-96` and `FileResource.process`
   (`docs-web/.../FileResource.java:307-311`) must look up `file.getUserId()` and fetch
   *that* user's key to read the bytes. No key escrow, no re-keying, no rotation;
   `FileDeletedAsyncListener.java:42` already defends against `user == null`.
2. **Content addressing is architecturally excluded.** Two users uploading the identical
   PDF produce two ciphertexts under two keys. Even *with* a hash you could not share
   the blob. Compare `kb`'s P4 — this is the one product where P4 is not merely absent
   but unreachable.
3. Because the key sits in `T_USER` beside the data and the salt is a source constant,
   this is obfuscation rather than a security boundary — while paying the full
   federation cost. Community fallout:
   [#605 *"Encryption key backup"*](https://github.com/sismics/docs/issues/605).

**A2. Zero connectors.** A repo-wide grep for
`dropbox|sharepoint|webdav|onedrive|s3|minio|nextcloud|google.?drive|smb|cifs|nfs|amazonaws`
over `*.java *.xml *.js *.md *.yml` (excluding `target/` and vendored libs) returns **two
hits, both false positives** (SQL aliases `rs.*`/`rs3` in
`LuceneIndexingHandler.java:265-267`). There is no storage abstraction at all —
`DirectoryUtil.getStorageDirectory()` returns a `java.nio.file.Path` called directly from
six sites, so object storage would mean rewriting call sites, not implementing an
interface.

**The single clearest signal in this entire survey:**
[#303 *"Support S3 (or compatible) for file storage"*](https://github.com/sismics/docs/issues/303)
was **opened by the maintainer himself on 2019-03-06 and is still open — 7.4 years,
20 reactions, 0 comments.** The author identified the storage-abstraction gap and
nothing happened. Also
[#396 *"Folder scanning (SMB or NFS directory)"*](https://github.com/sismics/docs/issues/396),
closed nine minutes after filing when the reporter found the importer.

**A3. Watch folder and IMAP both destroy the original.** The watch folder is not in the
server — it is a separate Node/Electron CLI (`docs-importer/`) hitting the public REST
API. Its own README:

> The daemon mode scan the input directory every 30 seconds for new files. Once a file
> is found and imported, it is **deleted**. You can set a `copyFolder` to copy the file
> to before deletion.

(Emphasis theirs.) IMAP: `docs-core/.../service/InboxService.java:87` searches
`new FlagTerm(new Flags(Flags.Flag.SEEN), false)` — **the "have I seen this" state is
the unread flag on the remote server** — and `:104` closes with
`ConfigType.INBOX_DELETE_IMPORTED`, expunging source messages.

### B. Identity

**B1.** `Document.java:22-24` — bare `@Id`, **no `@GeneratedValue`**, assigned in
application code: `DocumentDao.java:33` `document.setId(UUID.randomUUID().toString())`.
Random UUIDv4, `varchar(36)`, minted at ingestion, unrelated to content or source.

**B2. Source-side rename: undetectable by construction** — no path, mtime, inode, or hash
is ever recorded. *Post*-ingest rename (`FileResource.java:243-264`) has two defects
worth naming: **the Lucene index is not updated** (`LuceneIndexingHandler.java:548`
indexes `new TextField("filename", …)` but `FileResource.update` fires no
`FileUpdatedAsyncEvent`), and **the rename is not audited** — across all 27
`AuditLogUtil.create` call sites, `File` gets only `CREATE` (`FileDao.java:42`) and
`DELETE` (`:141`). **There is no `File` UPDATE audit record.**

**B3. "Move" does not exist, because folders do not exist.** Containment is
`Tag.parentId` (`Tag.java:42-43`) — nesting tags, not folders. `grep folder` over server
`*.java` hits exactly one semantic context: IMAP (`ConfigType.java:51 INBOX_FOLDER`).
The AngularJS frontend contains **zero** occurrences of `folder`. The
`DocumentResource` endpoint inventory is get/pdf/list/create/update/eml/delete —
**no move, no parent**. So "move" degrades to a set-difference on `T_DOCUMENT_TAG`
(`DocumentResource.java:1037-1052`), landing as one `AuditLogType.UPDATE` whose message
is just the title (`Document.java:268-270`); the old and new tag sets are never
recorded. **"This document moved from A to B" is not reconstructable from the audit
log**, and with M2M tags there is no canonical location to move *from*.

**B4. Soft delete that irreversibly destroys the content — the worst of both.**
`deleteDate` columns are real and pervasive, and every read path filters
`deleteDate is null`. But `DocumentResource.java:1005-1017` fires a
`FileDeletedAsyncEvent` per file, and `FileDeletedAsyncListener.java:58` →
`FileUtil.java:91-105` calls `Files.delete` on the ciphertext, the `_web` rendition, and
the `_thumb` **immediately**. A "restore" would resurrect a row pointing at bytes that
no longer exist. There is no trash UI and no restore endpoint; every `fa-trash` in the
partials is a plain delete. The maintainer confirmed it on
[#328 *"Trash feature (with restoring)"*](https://github.com/sismics/docs/issues/328),
**open since 2019-06-06**: *"There is no trash feature currently."* The thread has since
become a regulated-industry escalation, with users hiding the delete button via injected
CSS.

Two additional bugs found in that path, `DocumentDao.java:160` and `:165`:

```java
q = em.createQuery("update DocumentTag dt set dt.deleteDate = :dateNow where dt.documentId = :documentId and dt.deleteDate is not null");
```

`deleteDate is not null` — **inverted predicate** (the sibling statements at `:150` and
`:155` correctly use `is null`). These only re-stamp already-deleted rows; live tag
links and relations of a deleted document are never tombstoned. Separately,
`DocumentResource.java:1005` uses `fileDao.getByDocumentId`, which filters
`latestVersion = true`, while `DocumentDao.delete`'s bulk update tombstones **all**
versions — so **deleting a document soft-deletes old file versions without firing their
delete events, leaking their blobs and never decrementing quota**, recoverable only by
an admin running `POST /app/batch/clean_storage` (`AppResource.java:650-678`).

**B5. No content hashing anywhere in the codebase.** An exhaustive grep for
`checksum|md5|sha1|sha256|MessageDigest|Hashing.` over all `*.java` yields only:
`Hashing.md5()` for **Gravatar URLs** (`ImageUtil.java:76,82`, comment: *"Gravatar uses
MD5, nothing we can do about it"*), `HmacSHA1` for **TOTP** (`GoogleAuthenticator.java`),
and the encryption KDF. **The word "checksum" does not appear in the repository**, and
there is no checksum column in the original DDL or in any of the 31 `dbupdate-*.sql`
migrations. Requested twice, never built:
[#293 *"Prevent Uploading/give warning duplicate file…"*](https://github.com/sismics/docs/issues/293)
— open since 2019-01-30, the reporter even specifying *"checking file checksums, file
sizes and MIME types"* — and
[#515](https://github.com/sismics/docs/issues/515), closed, filed by a user whose IMAP
re-sends produced duplicates. Note those are precisely the two ingestion paths that
generate accidental duplicates, and neither can detect them.

### C. Sync — none, and no state to build it from

A grep for `cursor|incremental|etag|lastmodified|delta` over server `*.java` yields only
token-lifetime comments and schema-migration text. The two ingest paths keep no cursor:
IMAP state lives in the remote `\Seen` flag (non-transactional; two Teedy instances on
one mailbox both misbehave — cf.
[#691](https://github.com/sismics/docs/issues/691)), and the importer full-scans every
30 s with deletion as its bookkeeping. Post-ingest change detection is **impossible in
principle**: no path, mtime, size-on-source, inode, or hash is stored, and no code path
ever revisits a source.

The only outbound signal is webhooks — `WebhookEvent.java`, exactly six values
(`DOCUMENT_CREATED/UPDATED/DELETED`, `FILE_CREATED/UPDATED/DELETED`), fire-and-forget
HTTP with no delivery guarantee, sequence number, or replay. **Not usable as a change
feed.**

### D. History

**D1. No path/location history** — the concept cannot exist without paths or folders, and
a retag is indistinguishable from a title edit (B3).

**D2. Content version history — Teedy's one genuinely well-built feature.**
`File.java:76-89`:

```java
@Column(name = "FIL_IDVERSION_C")  private String versionId;
@Column(name = "FIL_VERSION_N", nullable = false)  private Integer version;
@Column(name = "FIL_LATESTVERSION_B", nullable = false)  private boolean latestVersion;
```

Version *chains*, not a counter: `versionId` is a shared lineage id, `version` the
ordinal, `latestVersion` the head pointer. `FileUtil.java:160-182` implements it
correctly — lazily minting `versionId` on first supersede, copying `order`, flipping the
predecessor's head flag. REST: `GET /file/{id}/versions`. Caveats: every version is a
full copy with no deltas and no dedup, quota is charged per version
(`FileUtil.java:196-197`), and old-version blobs leak on document delete (B4).

**D3. Tombstones and purge.** Metadata-only tombstones over already-destroyed content
(B4). The only purge machinery is a manual admin batch
`POST /app/batch/clean_storage` (`AppResource.java:650-703`) — and note that it
**hard-deletes orphan `T_AUDIT_LOG` rows** via a 7-way left join (`:682-691`). **The
audit log is garbage-collected by the same batch that reclaims disk.** No retention
policy, no scheduled purge.

**D4. AuditLog — three verbs, no values.** `AuditLog.java:22-65`, table
`T_AUDIT_LOG`: `LOG_IDUSER_C`, `LOG_IDENTITY_C`, `LOG_CLASSENTITY_C`, `LOG_TYPE_C`,
`LOG_MESSAGE_C varchar(1000)`, `LOG_CREATEDATE_D`. `AuditLogType.java:8-22` — the entire
vocabulary is **`CREATE`, `UPDATE`, `DELETE`**. `AuditLogUtil.java:24-42` stores
`getClass().getSimpleName()` and `loggable.toMessage()`, and `toMessage()` is a display
string, not a diff (`Document.java:268-270` → `return title;`). So a row says *"user X
UPDATEd Document ⟨uuid⟩, and here is its title"* — **which field changed, and its
previous value, are never recorded.** Coverage gaps: `File` has no UPDATE row at all.
Read path `AuditLogResource.java:57` is **hardcoded `PaginatedLists.create(20, 0)`** —
twenty rows, no offset parameter, no date filter, no export. This is a recent-activity
widget, not an audit trail.

### E. Architecture

**E1. Derived work keyed by file UUID, and reuse is unreachable.**
`FileProcessingAsyncListener.java:139-185` produces `<fileId>_web` (1280px JPEG, `:158`),
`<fileId>_thumb` (256px, `:164`), and OCR text into `T_FILE.FIL_CONTENT_C` (`:116`) →
Lucene `TextField("content", …)` (`LuceneIndexingHandler.java:554`). All three are
encrypted with the uploader's key and named by the file's random UUID; the naming is
hardcoded in three places and parsed back by string-splitting on `_`
(`AppResource.java:670`).

So: same PDF, two uploads → tesseract twice, PDFBox renders twice, two `_web`/`_thumb`
pairs, two `FIL_CONTENT_C` blobs, two Lucene documents. OCR is the expensive step —
`FileUtil.ocrFile` (`:62-84`) upscales to 3500px, greyscales, deskews, writes a TIFF and
**forks `tesseract` as a subprocess per page**, looped over every page at 300 DPI by
`PdfFormatHandler.java:63-67`. No cache is possible: no hash exists (B5) *and* each
user's ciphertext differs (A1).

A re-derive path exists (`POST /file/{id}/process`, `FileResource.java:286-325`) but is
one file at a time with no bulk endpoint —
[#280 *"Missing button reprocess file of document"*](https://github.com/sismics/docs/issues/280)
is **open since 2019-01-09**, the maintainer replying only *"You are right."* And
in-flight processing is simply lost on restart: `FileUtil.java:52`'s `processingFileSet`
is an in-memory `HashSet` with no recovery queue (cf.
[#538](https://github.com/sismics/docs/issues/538)).

On OCR policy the maintainer's position on
[#370](https://github.com/sismics/docs/issues/370) defines the model: *"Teedy decides if
OCR is needed if there is no text in the PDF document"*, and asked for a force-OCR
option, *"it's a very niche use case."* Confirmed in code at
`PdfFormatHandler.java:58` — `content.trim().isEmpty()` is the entire heuristic, so a
bad embedded text layer is permanent.

**E2. No plugin API, proven.** A grep for `plugin|ServiceLoader|extension` over all
`*.java` yields only `ImageIO.scanForPlugins()` (JDK codec SPI) and `getFileExtension`
substring noise. No `META-INF/services`, no annotation scanning. The two
plausible-looking interfaces are not extension points: `IndexingHandler` has exactly one
implementation and its `findByCriteria` hand-writes raw SQL against `T_ROUTE_STEP`
(`LuceneIndexingHandler.java:265-267`) — a leftover Elasticsearch seam; and
`FormatHandler` is a closed set of 8 classes resolved by `FormatHandlerUtil.find()`, so
**adding a format means editing and recompiling that class**. GitHub issue search for
`plugin OR extension OR api hook` → **TOTAL = 0**; nobody has ever asked. The
consequence is visible:
[#738 *"Automatic Metadata assignment via machine learning"*](https://github.com/sismics/docs/issues/738)
is open and can only ever land as a core patch by the one maintainer.

**E3. Stack.** Maven multi-module, Java 11, Jersey 3.0.10 on Jakarta EE, Jetty 11,
Hibernate 6.3, **hand-rolled SQL migrations** (`dbupdate-000-0.sql` … `-031-0.sql`
driven by a stored version integer — no Flyway/Liquibase), H2 **1.4.199** embedded
(a 2019 release; README says testing-only) or PostgreSQL, **Lucene 8.7 embedded on the
local filesystem** (so two app instances cannot share it), PDFBox, BouncyCastle,
`tesseract`/`ffmpeg` forked as OS subprocesses, Guava `EventBus` in-process,
**AngularJS 1.x (EOL December 2021)** with vendored unminified libs, **Log4j 1.2.17**
(EOL 2015). Single monolithic `ubuntu:22.04` container with 27 tesseract language packs,
`-Xmx1g`. Local `storage/`, local `lucene/`, in-memory processing set and in-process
EventBus together forbid horizontal scale-out: **the only scaling axis is a bigger box.**

### F. Practicalities

**F1. The maintenance numbers close the question.** GPL-2.0, single-licensed, **no CLA**
— with 46 distinct commit authors, relicensing is effectively impossible.

Releases: v1.11 **2023-03-12** (latest), v1.10 2022-01, v1.9 2021-01, v1.8 2020-03.
The POM has read `1.12-SNAPSHOT` for over three years; **v1.12 has never shipped.**

Commits per year over the full 1126-commit history:

```
2013:153  2014: 54  2015:151  2016:181  2017:108  2018:218
2019: 70  2020: 83  2021: 23  2022: 33  2023: 41
2024:  9  2025:  0  2026:  2
```

**Zero commits in all of 2025. Two in 2026** (a mail-template link fix, and
`Ajax: Mitigate possible XSS vulnerability (#794)` against the EOL AngularJS). The 2018
peak was 218/yr; the last 24 months total ~4.

Contributor distribution: `jendib` 477 + `Benjamin Gamard` 428 + `bgamard` 123 = **1028
of 1126 commits (91.3%) by one person**, who has largely stopped. No second committer
exceeds 16. 2557 stars, **109 open issues**, 4 open PRs, not archived.

Commercial situation: the README carries a centred sponsorship plea; `teedy.io` markets
a paid hosted service and has a `pricing` route, but it is an AngularJS SPA that serves
unrendered translation keys to a non-JS client, so **the pricing could not be read
first-hand**. A [SourceForge listing](https://sourceforge.net/software/product/Teedy/)
states €19/user/month — **unverified third-party data**. What *is* verifiable: the
GPL-2.0 source has **no feature gates, no license-key checks, no pro/enterprise code
paths**, so this is hosted-SaaS-alongside-GPL, not open core. **No maintainer statement
on the project's future exists that could be found** — [#274 *"Roadmap 2019?"*](https://github.com/sismics/docs/issues/274)
is closed, and a search for `maintained OR abandoned` returns only false positives.
Draw the inference from the commit graph.

**F2. Scale: the one published claim does not hold up.** README:54 says **"Tested to one
million documents"**. Traced via `git log -S`: commit `68729e3b`, 2018-04-01, *"more
tests + 1M tested"* — which changed **the README line and refactored one ACL test
file**. No benchmark, no harness, no dataset generator, no results, and nothing since.
The claim is 8 years old and predates file versioning, custom metadata, workflows, and
the Hibernate 5→6 and javax→jakarta migrations. **Unverifiable from source.** The
largest number named by an actual user is 30,000, and it was a complaint:
[#420 *"tmp folder is getting very large with 30000 documents"*](https://github.com/sismics/docs/issues/420).

**F3. Tracker counts** (`gh api search/issues`, `repo:sismics/docs is:issue`):
`external storage` **0** · `in place` 10 · `rename` 9 · `move` 17 · `duplicate` 27 ·
`S3` 3 · `webdav` 1 · `reprocess` 11 · `reindex` 2 · `plugin OR extension OR api hook`
**0**. The load-bearing ones are cited inline above; add
[#359 *"…just index pdf files in a locally stored folder?"*](https://github.com/sismics/docs/issues/359)
— an index-in-place ask, closed as a Docker question.

### Verdict on Teedy

The clearest **negative** in the survey, and instructive for *why*: its foundational
choices mutually foreclose the fix. Per-user-key encryption binds blobs to an uploader
identity so no two copies are comparable; the total absence of hashing means identity can
only be the ingest-time random UUID; UUID-keyed derivatives mean every duplicate re-pays
for tesseract; and with no path, mtime, or hash recorded, no source-side change is
observable even in principle. You cannot add dedup without hashing, cannot hash usefully
without breaking per-user encryption, and cannot cache derivatives without both.

Layered on that: soft delete that irreversibly destroys content, an audit log of three
verbs with no before/after values and a 20-row API ceiling whose rows are deleted by the
disk-cleanup batch, no folders so "move" is an unreconstructable tag diff, and no
extension point of any kind to work around it from outside. Credit where due: the file
version chaining is correctly designed, and the ACL/group/workflow model is more thorough
than most.

---

## 6. Cross-cutting comparison

### A — Ownership

| | Owns bytes? | Multi-source read-only federation? | Fate of the original |
|---|---|---|---|
| Paperless-ngx | yes, and rewrites its own paths from metadata | no source abstraction at all | **`unlink`ed** (`consumer.py:738`); IMAP configurably deleted/moved |
| Docspell | yes, `collective/category/id` | no; the "stores" are its *own* backends | **left in place** (client-side `dsc`); IMAP moved/deleted |
| Mayan EDMS | yes, copied **twice**, renamed to a UUID | no; many sources, all destructive | **deleted, no opt-out** for watch folder/storage |
| Papermerge | yes, UUID-sharded | impossible: one global backend, no `list()` primitive | untouched (upload-only), by omission |
| Teedy | yes, **encrypted per user** | zero connectors | **deleted** by the importer; IMAP expunged |

### B/C — Identity and sync

| | Document id | Source object id stored? | Rename test | Move test | Delete→restore | Cursor |
|---|---|---|---|---|---|---|
| Paperless-ngx | int autoincrement | **no** | fails | n/a (owns path) | soft delete, 30-day window, then DB purged | no |
| Docspell | opaque `Ident` | **no** | dedup suppresses the arrival; new name never learned | n/a | `ItemState.Deleted` + scheduled purge | no |
| Mayan EDMS | **32-bit** autoincrement (uuid field not unique) | **no** | fails; on-disk name diverges | cabinets are M2M, no location | flag on the row, identity preserved; nothing after purge | no — *the delete is the cursor* |
| Papermerge | UUID | **no** | fails | internal moves free; external invisible | **hard DELETE, no trash, bytes leak** | no |
| Teedy | UUID | **no** | fails | no folders; "move" = tag diff | tombstone over **destroyed** content | no |

The two grep results that settle A2/B2 for the whole category: searching the Paperless-ngx
`Document` model and every Docspell migration for `etag|remote_id|source_id|object_id`
returns **zero hits in both**. No product in this category persists any identifier
belonging to an external system. Mayan is the sharpest case — it *had* a `SourceLog`
model and **deleted it** (`sources/migrations/0025_delete_sourcelog.py`).

### D/E — History, derived work, extensibility

| | Location history | Content versions | Audit log | Derived work keyed by | Same bytes twice ⇒ re-OCR? | Plugin API |
|---|---|---|---|---|---|---|
| Paperless-ngx | none | yes (`root_document`/`version_index`), each version a full row **with its own OCR text** | **field-level diffs + m2m + actor** (django-auditlog) | document PK; caches `doc_{id}_*` | **yes** (dupes allowed by default in 3.0) | parsers only, via entry points |
| Docspell | none | none — but the **original is preserved separately** (`RAttachmentSource`) | timestamps + job log; **no field diffs** | `attachid` | **no** — arrival is deleted; but nothing is linked either | **addons**: sandboxed archives, typed triggers |
| Mayan EDMS | none | **`DocumentFile` (immutable bytes) / `DocumentVersion` (page assembly, `active` flag)** | actstream: no before/after, **has a built-in pruner** | row pk; cache filename hashes the *transformation list* | **yes** (twice, incl. paid OpenAI/Ollama drivers) | 25+ in-process registration points, CAA required |
| Papermerge | none (recoverable by replaying audit rows) | lineage fields, but a bump re-mints **every page UUID**; never pruned | **Postgres triggers, `old/new_values` JSONB — app-bypass-proof** | `Page.id` / `DocumentVersion.id` | **yes**, and worse: rotating 1 page of 200 re-OCRs 200 | none |
| Teedy | none | **version chains** (`versionId`/`version`/`latestVersion`) — correct | 3 verbs, no values, 20-row API, deleted by disk cleanup | file UUID **and per-user key** | **yes**, and reuse is *unreachable* | none |

**Nobody in this category caches derived work by content hash.** Four of five re-OCR
identical bytes. The fifth (Docspell) avoids the re-OCR by discarding the second arrival
entirely, which is suppression, not reuse — and it loses the information that the content
was seen at a second place.

### F — Maintenance health, side by side

| | License | Last release | Commits now | Contributor concentration | Stars |
|---|---|---|---|---|---|
| Paperless-ngx | GPL-3.0 | **v3.0.5, 2026-08-01** | **daily** | 397 contributors | 44.5k |
| Mayan EDMS | **GPL-2.0** (Apache→GPL at 4.6, 2024-01-11) | 4.12, 2026-08-17 (298 releases) | active | **1941/~2000 one author**; CAA required | ~680 |
| Docspell | AGPL-3.0 | **v0.43.0, 2025-03-15** (+ rolling nightly) | active, mostly deps | 46 contributors, one dominant | 2.3k |
| Papermerge | Apache-2.0 | **3.5.3, 2025-08-18** | **none since 2026-03-21** | **88% one author**; last commit *"Remove noisy dependabot"* | 528 |
| Teedy | GPL-2.0 | **v1.11, 2023-03-12** | **0 in 2025, 2 in 2026** | **91.3% one author** | 2.6k |

Only Paperless-ngx has a maintenance profile you could safely build a business on. Mayan
has excellent release engineering behind a single author and a copyright-assignment gate.
Docspell is sound but stalled on stable releases. Papermerge and Teedy are, on the
numbers, dormant.

---

## 7. Verdict

### G1. Does any of these solve federated durable identity over external sources?

**NO. Not partially — no.** Five independent lines of evidence, each sufficient on its
own:

1. **No product persists any external identifier.** No source-object-id, path, etag, or
   remote reference column exists on any document/file model in any of the five. Grep
   results in §6. Without somewhere to record "this document is that object over there",
   federated identity has no representation.
2. **Four of five destroy or mutate the source as part of ingestion** —
   `consumer.py:738` `unlink()`, Mayan's hardcoded `convert_dry_run_to_file_cleanup`,
   Teedy's importer README ("it is **deleted**"), plus IMAP expunge in Mayan, Docspell,
   Paperless-ngx and Teedy. Two of them use that deletion *as* their cursor.
3. **No cursor exists anywhere.** Every source-facing mechanism is either a full re-scan
   (Mayan `glob`/`listdir` per tick, `dsc upload --poll`, Teedy's 30-second `readdir`) or
   an inotify watch over a directory the product intends to empty. Mayan deleted the one
   model it had for source-side state.
4. **No location history exists anywhere.** Not one of the five can answer "what path did
   this document previously have". Mayan's cabinets are M2M with no ordering; Teedy has no
   folders at all; Papermerge overwrites `parent_id`.
5. **Nobody is asking.** Paperless-ngx: `nextcloud in:title` 0, `webdav in:title` 0,
   `"existing folder structure"` 0. Mayan: "index in place" — **zero results, the concept
   does not exist in the tracker**. Papermerge: effectively zero. Teedy: `external
   storage` 0. The one exception proves it — Teedy #303, the maintainer's own S3 request,
   open 7.4 years with 20 reactions and **zero comments**.

The category's answer to "the file moved" is *"we moved it, so we know where it is"*. That
is a coherent answer, and it is not available to a system whose premise is that the source
stays authoritative.

### G2. Could we use one instead of building? Could we learn from their model?

**Use one instead: no.** Adopting any of them means giving up the founding premise —
the source stops being the system of record on first ingest. For our stated corpus
(confidential investor documents in Dropbox, where the team keeps working in Dropbox),
Paperless-ngx would *empty the folder*, Mayan would delete each file after copying it
twice, and Teedy would encrypt each blob under one user's key. None of these is a
configuration mistake to be worked around; each is the product's ownership model working
as designed.

Nor is it a plausible fork target. Adding federation to any of them requires a new
identity model (a source-object table, a locations table, a cursor, and content-addressed
artifacts), which is the majority of what `kb` is. Papermerge's own reviewer summary is
the general case: *"the gap is not a missing feature — adding it would require a new
identity model."*

**Learn from their model: yes, substantially.** Ranked by what is actually worth copying:

1. **Mayan's `DocumentFile` / `DocumentVersion` split** — immutable blobs, separate from
   a *page-assembly* that says which pages of which files constitute the document, with an
   `active` flag for rollback. The most valuable single idea in the survey.
2. **Docspell's `RAttachmentSource`** — never reprocess from a derived artifact; always
   rewind to the pristine original. `ReProcessItem` copies the source back over before
   re-running.
3. **Papermerge's trigger-level audit log** — `old_values`/`new_values` JSONB installed
   as Postgres `AFTER INSERT OR UPDATE OR DELETE` triggers, so it cannot be bypassed by
   the application. Strictly stronger than an ORM-level log.
4. **Paperless-ngx's `django-auditlog` registration** — field-level diffs *including m2m
   changes* with an actor, and a UI that surfaces them, on by default.
5. **Docspell's addon system** — sandboxed external archives (docker/nix runners) with
   typed triggers (`final-process-item`, `final-reprocess-item`, `scheduled`,
   `existing-item`). The right shape for third-party enrichment; read it before we
   finalise the processor interface.
6. **Mayan's self-describing backends** — each backend declares `get_form_fields()` /
   `get_form_fieldsets()`, so a new backend gets configuration UI for free. Cheap, and it
   makes plugin authoring pleasant.
7. **Paperless-ngx's trash semantics** — a bounded retention window with a scheduled
   empty-trash task, and an `EMPTY_TRASH_DIR` escape hatch for the bytes.

### G3. What has this category figured out that a new project would naively get wrong?

This is the part that matters, and several of these are things *we currently get wrong*.

**1. A content hash is not an identity — and this is settled by experiment, not opinion.**
Paperless-ngx shipped `unique=True` on `checksum` and then wrote a migration whose entire
purpose is to remove it: `src/documents/migrations/0005_alter_document_checksum_unique.py`.
The same blank form filed in two client folders is two documents with two sets of
metadata, not one. Our `ContentObject` / `Document` split already encodes this correctly
— but our **tier-3 identity resolution pairs a vanished path against a new path by hash**
(`identity.py:94`, `188-200`), which means a *copy* is indistinguishable from a *move* at
the source. If a tier-3 user copies a file and deletes the original elsewhere in the same
scan window, we will merge two distinct documents. The category's lesson is precisely that
this equation is unsafe; we should require corroborating evidence (parent, size, mtime,
name similarity) and prefer creating a new document over a wrong merge.

**2. Version the hash algorithm, or pay for it later.** Paperless-ngx had to write
`0016_sha256_checksums.py` to bulk-recompute every stored checksum from MD5 to SHA-256.
Papermerge learned the shape and shipped `checksum` *and* `checksum_algorithm` (even
though it never populates them). **We have `content_objects.content_hash` as a bare
`String(128)` primary key with no algorithm tag** — and worse, `identity.py:452-453` takes
whatever the provider reports verbatim:

```python
def _hash_of(self, obs):
    if obs.content_hash:
        return obs.content_hash
```

Dropbox's `content_hash` is a **4 MB-block SHA-256 tree**, not a flat SHA-256. Our own
`VISION.md` capability table lists it as "hash w/o download ✓". So the same bytes in
Dropbox and in a local folder will produce **different `content_hash` values landing in
the same primary key namespace** — cross-provider dedup silently fails, and our "duplicate
→ reuse processing" exit criterion is satisfied only within a single provider. This is a
concrete bug our design invites today. Fix: make the hash a namespaced value
(`sha256:…`, `dropbox-v1:…`) and require a canonical algorithm for any cross-provider
identity claim.

**3. Never re-derive from a derived artifact.** Docspell's `RAttachmentSource` keeps the
untouched original beside the converted PDF, and `ReProcessItem` copies the original back
over before reprocessing. Paperless-ngx keeps the original alongside the archive
rendition unconditionally (`PAPERLESS_ARCHIVE_FILE_GENERATION`: *"Archive files are
stored alongside the original"*). Mayan states the invariant in its docs — *"The uploaded
files are never modified"*. **We do not store bytes at all**, which is the whole point —
but it means a tombstoned document cannot be reprocessed with a better model, and a
document whose source has been edited cannot have its *previous* version re-derived. Our
`DerivedArtifact` rows survive; the bytes they came from do not. We should decide this
deliberately: either an explicit optional content cache for retained versions, or a
documented, honest limit ("intelligence is retained; regeneration requires the source").
Silently having neither is the failure mode.

**4. Distinguish "a new file arrived" from "a new logical version".** Mayan's split is
the mature answer: `DocumentFile` is immutable bytes; `DocumentVersion` is an assembly of
pages drawn from any of those files, with an `active` flag so the canonical assembly can
be rolled back. Our `DocumentVersion` conflates the two — one row is both "bytes changed"
and "the current state". That works for a one-file-one-document corpus and breaks the
first time a document is a 3-part scan, or a page is appended, or a user wants to say
"revert to what this was in March". Note also Mayan's `active` flag: **which version is
canonical is a separate fact from which version is newest.** We derive `is_current` from
sequence, so we cannot express a rollback.

**5. An audit log is a field-level diff with an actor, not an event stream.** Our
`DocumentEventLog` records system-observed canonical events, which is a change *feed*.
That is not the same artifact as "who set this document type, from what, when" —
Paperless-ngx (django-auditlog, m2m included) and Papermerge (Postgres triggers,
`old_values`/`new_values` JSONB, unbypassable) both build the second thing. The moment we
allow a human to correct a summary, override a category, or fix an extracted date, we need
it too — and we need the **precedence rule** that stops the next sync silently overwriting
that correction. Nothing in our schema currently distinguishes machine-derived from
human-asserted metadata. Mayan and Paperless both keep them in separate tables. This is
the single most likely thing for us to get wrong on first contact with a real user.

**6. "Nothing is destroyed" does not survive shipping; design the retention policy now.**
Every product here that started with permanence grew a bounded window: Paperless-ngx
`EMPTY_TRASH_DELAY` (30 days) plus a cron task, Docspell's per-collective
`empty_trash_setting` schedule, Mayan's per-document-type `trash_time_period` /
`delete_time_period`. And every product that *didn't* has a pathology: Papermerge's
versions are never pruned so storage grows with editing rather than corpus size, and
Teedy's audit rows are garbage-collected by the disk-cleanup batch as an accident. Our P5
is unqualified — and our VISION states derived artifacts are **as sensitive as the
originals**, which makes indefinite retention of summaries and extracted text of a
deleted confidential document a compliance liability, not a feature. We need: a tombstone
retention window, a purge task, and an answer to "the source deleted it, please forget
it" that actually forgets.

**7. Own your own layout, and treat the path as derived.** Where these products *do* hold
identity, they hold it correctly, and Paperless-ngx is the sharpest example: it renames
its own files on disk from a template whenever metadata changes
(`update_filename_and_move_files`, `shutil.move`), because the row is the identity and the
path is a projection of it. Papermerge gets internal moves for free for the same reason —
paths key on row ids, never on the tree. The general principle is one we already hold (P1)
and should keep holding for *derived* artifact storage too: never let a derived artifact's
address encode anything mutable. Papermerge's 200-page rotate is what happens when you do
— and its attempted fix (`reuse_ocr_data` calling `None.copy_page()`) is what happens when
you try to patch that after the fact instead of fixing the addressing.

**8. Extensibility must be out-of-process, or it isn't extensibility.** Mayan has 25+
registration points, all in-process Django against ~60 pinned `==` dependencies, plus a
contributor-assignment agreement. Paperless-ngx has a well-specified `ConsumeTaskPlugin`
interface and then a **hardcoded literal list** (`tasks.py:198-213`); its only entry-point
mechanism is for parsers (new *file types*), not for enrichment (new *kinds of
intelligence*). Only Docspell got this right: sandboxed external archives with typed
triggers. Since our whole enrichment story is "processors as plugins", the lesson is that
an in-tree ABC is not sufficient — the boundary has to be a process boundary with a
declared contract, or third parties never arrive.

**9. Ingestion must be idempotent, and "the delete is my cursor" is not a cursor.**
Mayan says it in a comment: *"This task is not be retried because it runs on a schedule.
Retrying the task can cause the same source file to be uploaded twice"*
(`sources/tasks.py:40-41`) — and the corresponding bug report exists ([#1156](https://gitlab.com/mayan-edms/mayan-edms/-/work_items/1156) — staging
files not deleted ⇒ duplicate ingests). Papermerge's 2.x had the same failure as
[#104 *"infinity loop multiplication of files"*](https://github.com/papermerge/papermerge-core/issues/104).
Docspell's dedup is skipped when `retries != 0` (`DuplicateCheck.scala:49-51`), so a
retried job produces the duplicate it would have suppressed. **Every one of these
projects has shipped the same bug**, and the cause is always the same: identity is decided
at ingest time by a side effect rather than by a persisted key. Our cursor + registry
design avoids it structurally — but the lesson is that the *reconciliation scan* must be
idempotent too, and that a partial-failure path must never be able to create a second
document for an object we already track.

**10. Access control belongs at retrieval, and derived text is the leak.** Every product
here has a per-object ACL model that a new project would under-build: Mayan's ACLs plus
`Ownership`, Paperless-ngx's django-guardian permissions (with a *performance* PR for
permission-aware counting, [#10657](https://github.com/paperless-ngx/paperless-ngx/pull/10657)), Papermerge's `ownerships`/`shared_nodes`/`roles`,
Teedy's ACL/group model. Our connector contract has `get_permissions()`, but the registry
has nowhere to store the result and retrieval does not enforce it — and federating over
SharePoint means importing someone else's ACL semantics. Note the second half: extracted
text and summaries are the leak vector, because they escape the source's permission model
entirely. Our inspector is localhost-only, which is a stopgap, not a model.

**Net.** The category has not solved our problem and shows no interest in it. But it has
paid for nine or ten specific lessons about identity, versioning, originals, audit, and
retention — and by the evidence above, our current M1 schema gets **at least four of them
wrong today**: the un-namespaced hash across heterogeneous provider algorithms (#2), no
path from a tombstone back to regenerable bytes (#3), version/assembly conflation with no
rollback (#4), and no place for human-asserted metadata or its precedence over machine
output (#5). Those are the cheapest things we will ever fix, and they get expensive the
moment there is data in the tables.
