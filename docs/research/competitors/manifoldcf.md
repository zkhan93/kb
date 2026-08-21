# Apache ManifoldCF — adversarial evaluation

**Question:** is our durable-identity document platform redundant given ManifoldCF?

**Method:** read the source (shallow clone of `github.com/apache/manifoldcf`, HEAD `35b3ce68`, 2026-08-06),
the official docs at `manifoldcf.apache.org`, the wiki, JIRA and mailing-list archives.
All file paths below are relative to the repo root.

**Headline:** ManifoldCF is a *crawl scheduler and a change-detection engine*, not an identity or content
system. Its document identity is **whatever string the connector chooses, and in every shipped
filesystem-like connector that string is the path**. Its state store contains a version string and no
content. Deletes are hard `DELETE`s. There is no location history, no content history, no content-hash
dedup, and no derived-artifact store. It solves the *scheduling* half of the problem we are solving and
has essentially nothing to say about the *identity* half.

---

## A. IDENTITY

### A1. What is a document's identity?

It is an **opaque, connector-defined string**, and the framework deliberately refuses to give it any
meaning. From `framework/pull-agent/src/main/java/org/apache/manifoldcf/crawler/interfaces/IRepositoryConnector.java:47-49`:

> Each repository connector describes a set of documents that are known only to that connector.
> It therefore establishes a space of document identifiers. Each connector will only ever be
> asked to deal with identifiers that have in some way originated from the connector.

The docs ([writing-repository-connectors](https://manifoldcf.apache.org/release/release-2.28/en_US/writing-repository-connectors.html))
define it as:

> An arbitrary identifier, whose meaning determined only within the context of a specific repository
> connector, which the connector uses to describe a document within a repository

and require only that it carry:

> enough information to: Calculate a version string for the document; Find child references for the
> document; Get the document's content, metadata, and access tokens

with the explicit recommendation that "no additional information be included in the document
identifier, other than what is needed for the above."

**Crucially, nothing in the framework requires or even encourages the identifier to be stable.** There
is no `getStableId()`, no notion of a provider-native immutable file id, no aliasing table. The
identifier *is* the primary key.

#### Where identity is stored — two tables

**1. `jobqueue`** — the per-job crawl queue.
`framework/pull-agent/src/main/java/org/apache/manifoldcf/crawler/jobs/JobQueue.java:28-51`:

| field | type | note |
|---|---|---|
| `id` | BIGINT | PK |
| `jobid` | BIGINT | → `jobs.id` |
| `dochash` | VARCHAR(40) | SHA-1-ish hash of the document identifier |
| `docid` | LONGTEXT | the raw connector identifier |
| `checktime`, `failtime`, `failcount` | BIGINT | scheduling |
| `status` | CHAR(1) | 13-state machine (below) |
| `isseed` | CHAR(1) | seed / newseed / notseed |
| `docpriority` | FLOAT | |
| `checkaction` | CHAR(1) | RESCAN or REMOVE |
| `processid`, `seedingprocessid`, `needpriority*` | | cluster bookkeeping |

Unique index is `(dochash, jobid)` — `JobQueue.java:237`:
```java
IndexDescription uniqueIndex = new IndexDescription(true,new String[]{docHashField,jobIDField});
```

Note what is **absent from `jobqueue`: the version string.** `jobqueue` is transient crawl state, scoped
to a job. Delete the job, lose the queue.

**2. `ingeststatus`** — the durable "what have I sent where" table.
`framework/agents/src/main/java/org/apache/manifoldcf/agents/incrementalingest/IncrementalIngester.java:37-56`:

| field | type | note |
|---|---|---|
| `id` | BIGINT | PK |
| `connectionname` | VARCHAR(32) | → `outputconnections.connectionname` |
| `dockey` | VARCHAR(73) | **the identity key** |
| `componenthash` | VARCHAR(40) | sub-document component |
| `docuri` | LONGTEXT | URI in the output index |
| `urihash` | VARCHAR(40) | |
| `lastversion` | LONGTEXT | repository version string |
| `lastoutputversion` | LONGTEXT | output-connector version string |
| `lasttransformationversion` | LONGTEXT | pipeline version string |
| `changecount` | BIGINT | how many times it changed |
| `firstingest`, `lastingest` | BIGINT | timestamps |
| `authorityname` | VARCHAR(32) | |

`dockey` is 73 chars because it is literally `class + ":" + hash`
(`IncrementalIngester.java:2328-2331`):

```java
protected static String makeKey(String documentClass, String documentHash)
{
  return documentClass + ":" + documentHash;
}
```

The class header states the design intent plainly (`IncrementalIngester.java:27-35`):

> This class is responsible for keeping track of what has been sent where, and also the corresponding
> version of each document so indexed. […] A secondary purpose of this module is to provide a mapping
> between the key by which a document is described internally (by an identifier hash, plus the name of
> an identifier space), and the way the document is identified in the output space (by the name of an
> output connection, plus a URI which is considered local to that output connection space).

So: **identity = hash(connector-chosen string), scoped to an output connection.** Not source-independent
(re-point the job at a different connector and every key changes). Not path-independent, because —

#### What the shipped connectors actually use as the identifier

- **Filesystem** — the identifier *is* the canonical path. `connectors/filesystem/.../FileConnector.java:278`
  `File file = new File(documentIdentifier);` and seeding at line 218
  `String seed = new File(path).getCanonicalPath();`. The output URI is derived from it too
  (`convertToURI`, line 157-164: `new File(documentIdentifier).toURI().toURL().toString()`).
- **Dropbox** — the identifier is the **Dropbox path**, not the Dropbox `file_id`.
  `connectors/dropbox/.../DropboxRepositoryConnector.java:775` `activities.addSeedDocument(docPath);`
  and line 893 `activities.addDocumentReference(child.path, documentIdentifier, RELATIONSHIP_CHILD);`.
  Dropbox has offered a rename-stable `id:...` handle for years. The connector ignores it.
- **SharePoint** — path-based with type prefixes (`"D"`/`"S"`/`"/"`);
  `connectors/sharepoint/.../SharePointRepository.java:794-802`, and library identity is reconstructed
  by string surgery on the path (`siteLibPath = documentIdentifier.substring(...)`, line 1289-1292).
- **JCIFS/Windows shares, HDFS, web, RSS** — all URL/path.

**Verdict A1: identity is path-shaped in practice.** The abstraction permits a stable id; not one
shipped connector uses one.

### A2. THE RENAME TEST

A file `/docs/report.pdf` → `/docs/report-final.pdf`.

The connector's `addSeedDocuments` emits the new path. The framework hashes it, finds no `jobqueue` row,
inserts one as `STATUS_PENDING`. `processDocuments` runs, computes a version string, `checkDocumentNeedsReindexing`
returns true (no prior `ingeststatus` row for this `dockey`), the full document is refetched, re-extracted
through the pipeline, and re-ingested under a new `dockey` and a new `docuri`.

The old path is not re-seeded. At the end of the crawl it is in `STATUS_PURGATORY` and the cleanup phase
deletes it. From `JobQueue.java:96-98`:

> PURGATORY means a reference that was complete before, which means it will need to be deleted if
> it isn't included in this job session

The deletion goes through `IncrementalIngester.documentDeleteMultiple`
(`IncrementalIngester.java:1000+`), which calls the output connector's `removeDocument` and then
`performDelete` on the `ingeststatus` row.

**Result: a rename is a DELETE plus an ADD.** All derived work is destroyed and redone: Tika extraction,
any transformation-pipeline output, and every downstream embedding/summary keyed on the output URI.
This is precisely the failure mode our thesis targets, and it is unavoidable in ManifoldCF's model
because the identity *is* the name.

Two narrower observations that make it worse, not better:

- The version string cannot rescue you. `checkDocumentNeedsReindexing(documentIdentifier, newVersionString)`
  is keyed **by identifier** (`IProcessActivity.java:55-64`) — comparing to "the version we last stored
  *for this identifier*". A new identifier has no stored version, so the answer is always "reindex".
  There is no reverse lookup from version-string to identifier, no content hash index, nothing that
  could recognise "I have seen this exact document under another name."
- The `urihash` machinery looks superficially like it might help, but does the opposite. At
  `IncrementalIngester.java:3374-3386`, when a document's URI changes, the framework *deletes* the rows
  matching the old URI hash and calls `outputConnector.removeDocument(oldURI,...)`. When two identifiers
  collide on one URI it deletes the other one. It is a uniqueness enforcer, not an alias resolver.

### A3. THE MOVE TEST

Identical to A2, and for the same reason: for every shipped connector the identifier embeds the parent
path. `/a/report.pdf` → `/b/report.pdf` produces a different `dochash`, a different `dockey`, a
different `docuri`. Delete + add. Derived work discarded.

The framework does track parentage — `intrinsiclink`, `hopcount`, `hopdeletedeps`, `carrydown` tables,
via `addDocumentReference(childId, parentId, relationshipType)` — but this is a **link graph for
reachability and hop-count filtering**, not a location history. Nothing records "this identifier used to
live under that parent."

### A4. THE FOLDER-RENAME TEST (1000 files)

Worst case in the model. Renaming a folder changes the path prefix of all 1000 descendants, so:

- 1000 new `jobqueue` rows, 1000 full fetches, 1000 Tika extractions, 1000 output-connector adds.
- 1000 old rows fall into `PURGATORY`/`BEINGCLEANED` and are deleted, 1000 output-connector removes.

2000 operations and 1000 re-extractions for a single metadata change. For a `MODEL_ALL` connector
(the default — `BaseRepositoryConnector.java:64-68`, "Return the simplest model - full everything",
and this is what **SharePoint, Dropbox, JCIFS, web, RSS** all inherit or declare) the discovery of this
also requires a full re-enumeration of the corpus, because `MODEL_ALL` means:

> All existing documents will be rechecked when a crawl is done, every time.
> (`IRepositoryConnector.java:82-85`)

A folder rename in ManifoldCF is functionally a partial re-crawl. In our design it is a single row
update.

### A5. THE DELETE → RESTORE TEST

Delete: the document vanishes from seeding, ends the crawl in `PURGATORY`, and is removed. There is **no
tombstone**. `documentDeleteMultiple` issues a real SQL `DELETE` against `ingeststatus`
(`IncrementalIngester.java:1000-1030`, `performDelete` at 1568/2013) plus a `removeDocument` on the
output connector. The `jobqueue` row is likewise removed. Nothing is retained: no death timestamp, no
last-known version, no last-known path, no soft-delete flag anywhere in the schema.

The one thing that *resembles* a tombstone is `noDocument()` — and the javadoc is explicit that it exists
to avoid *churn*, not to preserve knowledge (`IProcessActivity.java`, `deleteDocument` javadoc):

> This method does NOT keep track of any document version information for the document and thus can
> lead to "churn", whereby the same document is queued, processed, and removed on subsequent crawls.
> It is therefore preferable to use noDocument() instead, in any case where the same decision will need
> to be made over and over.

`noDocument(id, version)` keeps an `ingeststatus` row with `docuri` NULL — the schema comment at
`IncrementalIngester.java:121-122` says "The document URI field, if null, indicates that the document
was not actually ingested!". That is a *"known, deliberately not indexed"* marker for a document that
still exists in the repository (unindexable MIME type, too long, excluded URL — see the
`activities.noDocument(...)` calls at `FileConnector.java:366,397,406,415,424,465`). It is not a record
of a document that used to exist. A genuinely deleted document gets `deleteDocument()`, which is a hard
delete.

Restore: brand new document. Full refetch, full re-extraction, full re-index, `changecount` resets to
zero, `firstingest` resets. History of the previous life is gone.

### A6. THE DUPLICATE TEST

**No content-based deduplication anywhere.** There is no content hash in any table (grep of all 31 tables:
`agents authconnections authconnectors authdomains authgroups carrydown connectors docbins events
hopcount hopdeletedeps ingeststatus intrinsiclink jobhopfilters jobnotifications jobpipelines jobqueue
jobs mapconnections mapconnectors notificationconnections notificationconnectors outputconnections
outputconnectors prereqevents repoconnections repohistory schedules throttlespec transformationconnections
transformationconnectors` — no content, no digest, no blob).

- **Same content, two paths, one repository:** two identifiers → two `dockey`s → processed twice,
  extracted twice, indexed twice.
- **Same content, two repositories:** worse. `dockey` embeds the identifier *class* (the connection's
  identifier space) and `ingeststatus` rows are additionally scoped **per output connection**
  (`connectionname` is part of the row). Two jobs over two connections do all the work twice, with no
  shared state at all.
- **The one dedup that exists is URI-collision**, described in A2: if two documents claim the same output
  URI, one is deleted. That's index hygiene, not work reuse.

The name `IFingerprintActivity` is misleading — it contains no fingerprinting.
`framework/pull-agent/.../IFingerprintActivity.java` is five predicates only:
`checkDateIndexable`, `checkMimeTypeIndexable`, `checkDocumentIndexable(File)`, `checkLengthIndexable`,
`checkURLIndexable`. They ask the output connector "would you accept this?"; they compute no digest.

---
