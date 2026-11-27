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

## B. SYNC / INCREMENTAL MODEL

### B1. The version-string mechanism, precisely

Note first a naming trap: `getDocumentVersions()` **no longer exists**. It was the 1.x API and was
collapsed into `processDocuments()` in 2.0. The current contract is
`IRepositoryConnector.processDocuments(String[] documentIdentifiers, IExistingVersions statuses,
Specification spec, IProcessActivity activities, int jobMode, boolean usesDefaultAuthority)`.

**Who computes it: the connector, entirely.** The framework never inspects its contents. Docs
([writing-repository-connectors](https://manifoldcf.apache.org/release/release-2.25/en_US/writing-repository-connectors.html)):

> A simple string, used for comparison purposes, that allows ManifoldCF to figure out if a fetch or
> ingestion operation needs to be repeated as a result of changes to the document specification in
> effect for a document, or because of changes to the document itself

> The document version string is used by ManifoldCF to determine whether or not the document or
> configuration changed in such a way as to require that the document be reprocessed... what a connector
> writer needs to do is include everything in the version string that could potentially affect how the
> document gets processed. That may include the version of the document in the repository, bits of
> configuration information, metadata, and even access tokens (if the underlying repository versions
> these things independently from the document itself).

> connectors usually do not process the document again if the returned version string agrees with the
> version string it has stored.

**The full disposition contract** — `IProcessActivity.java:28-43`, verbatim:

> (1) The connector's processDocuments() method is called with a set of documents to be processed.
> (2) The connector computes a version string for each document in the set as part of determining
>    whether the document indeed needs to be refetched.
> (3) For each document processed, there can be one of several dispositions:
>   (a) There is no such document (anymore): deleteDocument() called for the document.
>   (b) The document is (re)indexed: ingestDocumentWithException() is called for the document.
>   (c) The document is determined to be unchanged and no updates are needed: nothing needs to be called
>     for the document.
>   (d) The document is determined to be unchanged BUT the version string needs to be updated: recordDocument()
>     is called for the document.
>   (e) The document is determined to be unindexable BUT it still exists in the repository: noDocument()
>    is called for the document.
>   (f) There was a service interruption: ServiceInterruption is thrown.
> (4) In order to determine whether a document needs to be reindexed, the method checkDocumentNeedsReindexing()
>    is available to return an opinion on that matter.

The comparison is a **string equality test against `ingeststatus.lastversion`, looked up by
`dockey = class:hash(identifier)`**. Three independent version strings are compared, and *any* mismatch
forces reprocessing: `lastversion` (repository), `lasttransformationversion` (pipeline), and
`lastoutputversion` (output connector). That is a genuinely good design point — changing a Tika setting
or a Solr field mapping correctly invalidates the affected documents.

What it is not: a content identity. The version string is compared only within one identifier. It is
opaque, unordered, unparsed, and never used as a lookup key.

A real example, `FileConnector.java:353` — the version string for a local file is essentially
`mtime + length`; for Dropbox, `DropboxRepositoryConnector.java:922`, it is the Dropbox `rev`. Then:

```java
if (!activities.checkDocumentNeedsReindexing(documentIdentifier,versionString))
  continue;
```

**Triggers for reprocessing**, exhaustively:
1. Version string differs from the stored one for that identifier.
2. Transformation- or output-connector version string differs (pipeline config changed).
3. Job specification changed — the framework nulls `jobs.seedingversion`
   (`IRepositoryConnector.java:171-172`: "When a job's specification is changed, the framework
   automatically resets the seeding version string to null").
4. The identifier is new to the queue — including every rename and move.
5. Expiration / recrawl interval elapsed on a continuous job (`jobs.intervaltime`, `maxintervaltime`,
   `expirationtime`).

### B2. How incremental state is persisted

Three layers, none of which contain document content:

- **`jobs`** — one row per job; holds `seedingversion` (the connector's own resume cursor, opaque
  LONGTEXT), `type` (continuous/specified), `intervaltime`, `maxintervaltime`, `expirationtime`,
  `reseedinterval`, `reseedtime`, `hopcountmode`, and a 40+ value `status` state machine
  (`Jobs.java:80-129`).
- **`jobqueue`** — per-job, per-document crawl state; the 13-state machine (§A1). Transient: scoped to a
  job and to a crawl session.
- **`ingeststatus`** — the durable incremental record: `dockey`, `componenthash`, `docuri`, `urihash`,
  the three version strings, `changecount`, `firstingest`, `lastingest`. Scoped **per output connection**.

Plus the graph/aux tables: `carrydown` (metadata passed parent→child during discovery), `intrinsiclink`
+ `hopcount` + `hopdeletedeps` (link graph and hop-distance filtering), `prereqevents` + `events`
(ordering constraints), `docbins` / `throttlespec` (per-bin throttling), `repohistory` (activity log).

Full table list (31, from `grep 'super(database,"' framework/`): `agents, authconnections,
authconnectors, authdomains, authgroups, carrydown, connectors, docbins, events, hopcount, hopdeletedeps,
ingeststatus, intrinsiclink, jobhopfilters, jobnotifications, jobpipelines, jobqueue, jobs, mapconnections,
mapconnectors, notificationconnections, notificationconnectors, outputconnections, outputconnectors,
prereqevents, repoconnections, repohistory, schedules, throttlespec, transformationconnections,
transformationconnectors`.

Notice: **no content table, no derived-artifact table, no digest, no alias, no tombstone.**

### B3. How deletions are detected — the purgatory sweep

There is no delete feed. Deletion is inferred by **set difference between crawl sessions**, implemented
as the `jobqueue.status` purgatory states. From `JobQueue.java:88-113`, verbatim:

> UNCHANGED represents a document that was previously COMPLETE, and is eligible
>   to be discovered or seeded, but hasn't been yet.  This is different from PURGATORY because
>   UNCHANGED documents are not cleaned up at the end, but PURGATORY documents are.
> PURGATORY means a reference that was complete before, which means it will need to be deleted if
>   it isn't included in this job session)
> PENDINGPURGATORY means a reference that was complete before, but which has been rediscovered in
>   this job session, but hasn't been scanned yet
> ...
> BEINGCLEANED means that the document is queued because the owning job is in the SHUTTINGDOWN
>   state, and the document was never encountered during the crawl.

So: at job start, previously-complete rows are marked PURGATORY; anything re-seeded or re-discovered
moves to PENDINGPURGATORY; at `STATUS_SHUTTINGDOWN` the leftovers become `BEINGCLEANED` and are deleted.
`ELIGIBLEFORDELETE` and `HOPCOUNTREMOVED` cover the "no longer reachable" cases.

Consequences worth naming:

- **A complete, reliable enumeration of the corpus is required for correct deletion.** The connector
  models are declarations about how complete seeding is (`IRepositoryConnector.java:82-103`):
  `MODEL_ALL` ("All existing documents will be rechecked when a crawl is done, every time"),
  `MODEL_PARTIAL` ("the previous seeds are lost and cannot be retrieved"),
  `MODEL_ADD` / `MODEL_ADD_CHANGE` / `MODEL_ADD_CHANGE_DELETE`, and the `CHAINED_*` variants for
  hierarchies discovered by following references. Only `MODEL_ADD_CHANGE_DELETE` and its chained form
  let deletions be discovered incrementally; **`MODEL_ALL` is the default**
  (`BaseRepositoryConnector.java:64-68`: "Return the simplest model - full everything"), and SharePoint,
  Dropbox, JCIFS, web and RSS all sit at `MODEL_ALL`.
- **Continuous jobs never reconcile deletions of unreachable documents.**
  `IRepositoryConnector.java:106-107`, verbatim:
  > For a once-only job, it is essential that documents that are processed by processDocuments() always
  > queue up their child links, This is not true for continuous jobs, which never delete unreachable
  > links because they never terminate.

  So the two job modes are a trade: once-only reconciles but must re-enumerate; continuous never
  re-enumerates but leaks deletions.
- A connector may also report deletion directly from `processDocuments` — `deleteDocument(id)` when the
  fetch 404s. `FileConnector.java:278-281`:
  ```java
  File file = new File(documentIdentifier);
  if (!file.exists())
    activities.deleteDocument(documentIdentifier);
  ```

### B4. Push / event support

**None for ingestion.** There is no inbound webhook, no change-feed listener, no push endpoint. The
Web API (`framework/pull-agent/.../ManifoldCF.java:3290+`, `executePostCommand` at 3580) exposes job CRUD,
`jobstatuses`, `start`, `abort`, `pause`, `reseed/<jobid>` — i.e. you can *trigger* a crawl externally,
but you cannot hand ManifoldCF a document or a change event. The closest thing to push is calling
`POST reseed/<jobid>` from your own webhook receiver, which still causes a seeding pass.

`INotificationConnector` is not an event ingress. Its own javadoc:
> The purpose of the notification connector is to notify people of job interruptions.

That is outbound only (Slack/email on job end), driven by job states `READYFORNOTIFY`,
`NOTIFYINGOFCOMPLETION`, `READYFORDELETENOTIFY`.

The connector may consume a provider change feed *inside* `addSeedDocuments` — the `lastSeedVersion`
parameter exists exactly to carry a cursor across seeding passes, and CMIS/Alfresco/Nuxeo/CSV do declare
`MODEL_ADD_CHANGE(_DELETE)`. But the poll is still driven by ManifoldCF's scheduler, not by the provider.

### B5. Job model, and whether it reconciles

Two types (`IJobDescription.java:41-42`):
```java
public final static int TYPE_CONTINUOUS = 0;    // Never stops, just reschedules individual documents indefinitely
public final static int TYPE_SPECIFIED = 1;     // Stops when out of documents to process; never reschedules documents
```

Plus `schedules` (time windows), `startmethod` (`START_WINDOWBEGIN` / `START_WINDOWINSIDE`),
`reseedinterval` for continuous jobs, and per-document recrawl bounds a connector can set via
`setDocumentScheduleBounds(...)`. The job state machine has ~43 states (`Jobs.java:80-129`) covering
window expiry, pausing, aborting-for-restart, cleanup, and notification — this is serious, battle-tested
scheduling machinery, and it is the part of ManifoldCF genuinely worth respecting.

Reconciliation: **only once-only (`TYPE_SPECIFIED`) jobs reconcile**, via the purgatory sweep at
`SHUTTINGDOWN`. Continuous jobs do not (see B3). A "minimal" run mode exists
(`STATUS_STARTINGUPMINIMAL`) that skips the expensive queue reload. This is the same trade every crawler
faces, and it is exactly the trade a durable-identity model plus a provider delta cursor is meant to
eliminate.

---

## C. HISTORY

### C1. Location history — none.

Nothing anywhere records a document's previous identifier, path, or parent. `intrinsiclink` records the
*current* parent→child edges for hopcount purposes and is rewritten as the graph changes; `carrydown`
records metadata inherited from the current parent. `repohistory`
(`framework/pull-agent/.../RepositoryHistoryManager.java:28-41`) is an **activity log**, not a document
history: `id, owner, starttime, endtime, datasize, activitytype, entityid, resultcode, resultdesc`. It
tells you "at 14:02 a `read` activity on entity `/docs/report.pdf` returned OK, 40KB". It is retention-
trimmed, keyed by connection not by document, and carries no notion of the same document under a former
name. You cannot reconstruct "this file was renamed" from it — the two events are simply unrelated rows.

### C2. Content version history — none.

`ingeststatus` stores exactly **one** version string per (output connection, dockey, componenthash).
`changecount` is a counter, not a log. Previous versions of the content, previous extractions, previous
metadata: all overwritten. `IncrementalIngester.java:3374-3386` shows the update path deleting the old
URI's rows outright.

### C3. Tombstones vs hard deletes — **hard deletes.**

Documented in §A5. `documentDeleteMultiple` → `outputConnector.removeDocument(uri, ...)` +
`performDelete` on `ingeststatus`. The `noDocument()` / null-`docuri` state is a "present but not
indexable" marker for a live document, not a tombstone for a dead one. There is no soft-delete column,
no `deleted_at`, no retention of last-known state.

---

## D. ARCHITECTURE

### D1. Is derived content cached and reusable? **No. ManifoldCF is a pipe.**

This is the decisive architectural finding.

Document bytes enter as an `InputStream` on a `RepositoryDocument`, flow through the transformation
pipeline, and exit into an output connector. Nothing is retained. Evidence:

- **No table can hold it.** All 31 tables are listed in §B2. There is no content column, no blob store,
  no filesystem cache directory in the schema. `ingeststatus` holds version strings and URIs only.
- **Tika extraction is in-flight and discarded.** `connectors/tika/.../TikaExtractor.java:161`
  `addOrReplaceDocumentWithException(String documentURI, VersionContext pipelineDescription,
  RepositoryDocument document, String authorityNameString, IOutputAddActivity activities)` — line 235
  `tikaParser.parse(document.getBinaryStream(), metadata, handler);` — the parsed text is put on the
  downstream `RepositoryDocument` and handed to the next stage. Once the output connector returns, the
  extracted text exists only inside Solr/Elasticsearch.
- **The `IProcessActivity` javadoc for `ingestDocumentWithException` confirms the streaming contract:**
  "*data is the document data. The data is closed after ingestion is complete.*" And `documentURI` is
  "*the URI to use to retrieve this document from the search interface (and is also the unique key in
  the index)*" — the index, not ManifoldCF, is the store.

Implication for our thesis: **even if ManifoldCF had durable identity, it has nothing to protect.** There
are no derived artifacts in ManifoldCF for a rename to destroy — the expensive work is destroyed in the
*output system*, where ManifoldCF just issued a delete and an add. Our "don't throw away extraction,
summaries, embeddings" requirement presupposes a store of derived artifacts, which ManifoldCF
categorically is not. This is not a gap we could patch; it is the opposite architecture.

### D2. Connector types and the extension interface

Five connector types:

| type | interface | role |
|---|---|---|
| Repository | `IRepositoryConnector` | source: seed + process documents |
| Output | `IOutputConnector` | sink: index/remove documents |
| Transformation | `ITransformationConnector` | in-pipeline mutation (Tika, metadata, filters) |
| Authority | `IAuthorityConnector` / mappers | resolve a user to access tokens for security-trimmed search |
| Notification | `INotificationConnector` | outbound job-completion alerts |

`IRepositoryConnector` is small at the surface — the two methods that matter are:
```java
String addSeedDocuments(ISeedingActivity activities, Specification spec,
                        String lastSeedVersion, long seedTime, int jobMode);
void   processDocuments(String[] documentIdentifiers, IExistingVersions statuses,
                        Specification spec, IProcessActivity activities,
                        int jobMode, boolean usesDefaultAuthority);
```
plus `getConnectorModel()`, `getRelationshipTypes()`, `getBinNames()` for throttling, and
`getActivitiesList()`.

The cost is not the interface — it is the **UI and configuration surface**. Every connector must
hand-write Velocity HTML templates and the corresponding `outputConfigurationHeader` /
`processConfigurationPost` / `outputSpecificationBody` methods for the crawler-UI tabs, plus a
`Messages`/resource-bundle class for i18n. Real line counts (`*.java` under `src/main`):

| connector | LOC |
|---|---|
| Slack | 1,421 |
| Dropbox | 1,566 |
| RocketChat | 1,636 |
| GoogleDrive | 1,944 |
| Nuxeo | 1,950 |
| Filesystem | 2,695 |
| Jira | 3,738 |
| Confluence v6 | 5,436 |
| JCIFS (Windows shares) | 6,022 |
| SharePoint | 11,956 |

`connectors/newgeneric` is the skeleton and is already 941 LOC before doing anything. **~1,500–2,000 LOC
of Java is the realistic floor for a new repository connector**, and roughly half of it is Velocity-
template UI plumbing rather than repository logic. That is a meaningful tax compared with a modern
declarative connector interface.

### D3. Library, service, or application? **A full application.**

- **Java**, Ant + Maven build, ~46 connector modules. 2.31 targets Java 25 (`CHANGES.txt`:
  `CONNECTORS-1784: Core Performance & Modernization (The Java 25 Leap)`; 2.30 moved to OpenJDK 21 via
  `CONNECTORS-1779`).
- **A relational DB is mandatory** and holds all state. Supported:
  `DBInterfacePostgreSQL`, `DBInterfaceMySQL`, `DBInterfaceMariaDB`, `DBInterfaceHSQLDB`
  (`framework/core/src/main/java/org/apache/manifoldcf/core/database/`). PostgreSQL is the production
  choice; HSQLDB is the demo. **No SQLite.** The schema is created and migrated by Java code
  (`install()` methods), not by migration files.
- **Servlets + Jetty.** `framework/crawler-ui` (Velocity/JSP web UI), `framework/api-service`,
  `framework/authority-service`, `framework/combined-service`, `framework/jetty-runner`,
  `framework/spring-boot-app`, plus a `Dockerfile`.
- **Deployment modes:** single-process (`example-singleprocess`), multi-process with a file-based or
  **ZooKeeper**-based lock/sync manager (`example-multiprocess-zk`) for clustering.
- Optional proprietary JARs for Documentum/FileNet/Meridio/LiveLink (`lib-proprietary`,
  `mod-authz-annotate`).

You do not embed ManifoldCF. You deploy it, point it at Postgres, configure jobs in its web UI or REST
API, and it pushes into your search index. Architecturally it is a **sibling of your system, not a
component of it** — a second stateful service with its own database, its own job model, and its own
opinion about what a document is.

---

## E. PRACTICALITIES

### E1. License and maintenance health — alive, but a one-person maintenance project

**License:** Apache License 2.0 (`LICENSE.txt`). Clean, permissive, no CLA issues for us. Some
connectors need proprietary JARs the user must supply (`lib-proprietary`: Documentum, FileNet, Meridio,
LiveLink) — not shippable by us.

**Releases** ([manifoldcf.apache.org](https://manifoldcf.apache.org/en_US/index.html)):

| release | date |
|---|---|
| 2.31 | 30 Jul 2026 |
| 2.30 | 11 Apr 2026 |
| 2.29 | 12 Sep 2025 |
| 2.28 | 15 Jan 2025 |

So **not dormant** — a release shipped seven weeks ago, and the project graduated from the Incubator in
May 2012 with continuous releases since. But look at *what* ships.

**Commit cadence** (from the clone; note the clone is depth-500 so pre-2016 counts are truncated):

| year | commits |
|---|---|
| 2019 | 169 |
| 2020 | 65 |
| 2021 | 54 |
| 2022 | 70 |
| 2023 | 35 |
| 2024 | 180 |
| 2025 | **17** |
| 2026 (to Aug) | 56 |

Monthly, over the 24 months from Sep 2024, **eight months have zero commits** (Feb/Mar/Apr 2025,
Jun 2025, Aug 2025, Nov/Dec 2025, Feb 2026), and the busy months are release mechanics.

**Contributors since Aug 2024:** Piergiorgio Lucidi 114, guylaine-bassette 7, Markus Schuch 2,
Mingchun Zhao 1, plus one ASF bot commit. **This is a single-maintainer project.** (All-time in the
clone window: Karl Wright 823 — the original MetaCarta author, now inactive — then Lucidi 261.)

**What the recent releases contain** (`CHANGES.txt`, verbatim titles):
- 2.31: `CONNECTORS-1784: Core Performance & Modernization (The Java 25 Leap)` — one item.
- 2.30: Docker image slimming, Nuxeo client bump, a MySQL NPE, a JNA version alignment,
  `CONNECTORS-1779: Upgrade to OpenJDK 21`, a service-interruption fix, a null-guard.
- 2.29: copyright footer year, an S3 bucket-exclude fix, a Windows-repository error, KEYS file admin,
  dependency alignment.
- 2.28: CVE fixes, PostgreSQL JDBC bump, a JDBC-authority UI bug, a Maven plugin fix,
  `CONNECTORS-1752: Solr 9 Ingester connector`, a web-connector SSL redirect fix.

That is **dependency maintenance and CVE hygiene, not feature development.** The last genuinely new
capability is the Solr 9 ingester (2.28, Jan 2025); before that, the Solr 9 *output* connector
(CONNECTORS-1740, Nov 2022).

**Connector-level staleness is the real story.** Every connector directory shows a 2026-07-30 commit, but
that is a repo-wide sweep (release prep + the Java-25 modernization touching all modules). Filter it out
and look at the last commit to *connector logic*:

- `connectors/filesystem/.../src/main/java` — last functional change **2018-04-12**
  (before that 2017-11-03, 2017-07-06).
- `connectors/dropbox` — no functional commit in the clone window at all; every entry is
  "Preparing 2.xx", the Maven/Ant dep alignment, or the Java-25 sweep.
- `connectors/sharepoint` — same. Last real content: the version-string revamp comments are dated
  `9/21/2013` in the source (`SharePointRepository.java:1006,1493`).
- `connectors/livelink` — last touched **2019-08-15**, and CONNECTORS-1566 (2019) declares the LiveLink
  LAPI connector *deprecated* in favour of a CSWS replacement.

**Honest verdict on health:** the *framework* is maintained (builds on modern Java, CVEs patched,
Docker image published). The *connectors* — the only reason anyone would adopt it — are frozen at
roughly 2018. One person is keeping the lights on. Betting a 2026 product's connector layer on this is a
bet that one volunteer keeps caring, and history says he cares about the build, not the connectors.

### E2. Connector coverage — and the two that matter to us are both broken

46 modules under `connectors/`. Repository connectors: activedirectory (authority), alfresco-webscript,
amazons3, cmis, confluence-v6, csv, documentfilter, dropbox, email, filesystem, generic, googledrive,
gridfs, hdfs, jcifs (Windows shares), jdbc, jira, ldap (authority), livelink, mongodb, nuxeo, rocketchat,
rss, sharepoint, slack, solr (as ingester), webcrawler, wiki. Outputs: solr, elasticsearch,
amazoncloudsearch, opensearchserver, kafka, searchblox, gts, nulloutput. Transformations: tika,
tikaservice, tikaservice-rmeta, opennlp, html-extractor, forcedmetadata, contentlimiter, documentfilter.
Proprietary (JARs not shipped): Documentum, FileNet, Meridio.

**Dropbox: exists, and is dead code.** `connectors/dropbox/pom.xml:226-228` depends on
`org.syncloud:dropbox-client:1.5.3`, and `DropboxSession.java:29-44` imports
`com.dropbox.client2.DropboxAPI`, `com.dropbox.client2.session.WebAuthSession`,
`com.dropbox.client2.DropboxAPI.DeltaEntry`. That is the **Dropbox Core API v1 Java SDK**.
Dropbox [retired API v1 on 28 September 2017](https://dropbox.tech/developers/api-v1-shutdown-details);
v1 endpoints have returned `{"error": "v1_retired"}` for nine years. `WebAuthSession` is also the old
OAuth 1 flow. **The ManifoldCF Dropbox connector cannot connect to Dropbox.** It has not been ported to
API v2 and there is no JIRA issue proposing it.

**SharePoint: on-premises SOAP only, capped at SharePoint 2016.** The version dropdown
(`connectors/sharepoint/.../editConfiguration_Server.html:29-55`) offers exactly:
`2.0 (2003)`, `3.0 (2007)`, `4.0 (2010)`, `5.0 (2013)`, `6.0 (2016)`. Nothing later. The transport is
Apache **Axis 1** SOAP against `_vti_bin` web services (`SPSProxyHelper.java:44-61` imports
`org.apache.axis.*`; `connectors/sharepoint/wsdls/` holds the legacy WSDLs). There is **no Microsoft
Graph code anywhere in the repo** and no modern OAuth/MSAL.

SharePoint Online is explicitly out of scope. CONNECTORS-1133 ("Connector for Sharepoint Office 365",
2015-01-04) was resolved **Invalid**, with Karl Wright answering:

> Unless you can install the MCF sharepoint plugin into the instance in the cloud, you cannot crawl a
> cloud instance.

The SharePoint connector's full-fidelity ACL mode requires a **custom server-side plugin installed into
the SharePoint farm**: `connectors/sharepoint/wsdls/MCPermissions.wsdl:133` binds to
`http://localhost/_vti_bin/MCPermissions.asmx`, an endpoint that only exists if you deploy ManifoldCF's
own SharePoint plugin. Impossible on SharePoint Online. Only four SPO-adjacent tickets exist in the
entire JIRA history (last one 2020), and a JIRA text search for "Graph API" returns two results, neither
about Microsoft Graph. **OneDrive: zero tickets, no connector.**

Other stale/notable:
- `jcifs` (Windows shares): CONNECTORS-1498 "Support SMBv2/v3 protocol for Windows Shares connector"
  (2018) → **Won't Fix**. SMBv1 only, which modern Windows disables by default.
- `livelink`: deprecated (CONNECTORS-1566), last touched 2019.
- `googledrive`: last real work CONNECTORS-1758 "Google drive api upgrade" (Jun 2024) — one of the very
  few connectors to get a modern API bump.
- No connector for: OneDrive, Box, Notion, Google Workspace beyond Drive, Nextcloud/WebDAV, SFTP,
  modern S3-compatible object stores beyond `amazons3`, Slack Enterprise Grid, Teams, Confluence Cloud
  (the connector is `confluence-v6`, i.e. server/DC).

**For our two named v1 targets — Dropbox and SharePoint Online — ManifoldCF's connector coverage is
zero usable connectors.** This single-handedly destroys the "just wrap its connectors" plan (see F2).

### E3. Scale evidence

Official numbers are old and modest.

The [FAQ](https://cwiki.apache.org/confluence/display/CONNECTORS/FAQ) reports a filesystem crawl at
**"35 documents/second"** with PostgreSQL 8.3 on a Dell laptop, and **"31 docs/second"** on a
dual-core tower, "almost totally CPU bound", with degradation over long crawls "due to database dead
tuple accumulation and reindexing activities". It also records the MetaCarta operational lesson:

> At MetaCarta, we discovered that almost always the repository being crawled was the bottleneck.

The [performance-tuning page](https://manifoldcf.apache.org/release/release-2.28/en_US/performance-tuning.html)
reports **"as fast as 57 documents per second to 16 documents per second"** across **306,944 documents**
on various hardware. It also documents the operational tax: PostgreSQL "requires periodic maintenance
… called vacuuming", with `VACUUM FULL` recommended, and a db-pool sizing formula
`worker_thread_count + delete_thread_count + expiration_thread_count + cleanup_thread_count + 10 <
manifoldcf_db_pool_size`.

The JIRA history corroborates that the database is the scaling wall, repeatedly:
CONNECTORS-678 "Postgresql generating unusual and slow (76 second) plans for stuffer queries"
(**Won't Fix**), CONNECTORS-783 "Timeout happens when opening showjobstatus.jsp",
CONNECTORS-1156 "Can't shut down agents service when automatic ANALYZE TABLE … is happening",
CONNECTORS-1592 "Found long running query in manifold scheduled job" (**still Open**, 2019),
CONNECTORS-640 "Possible deadlock on PostgreSQL",
CONNECTORS-1747 "Add a property to disable logging hop count to database".

Larger figures circulate (12.4M SharePoint documents, 47.8M JDBC rows) but I could only trace them to a
single low-credibility journal article, not to ASF sources or a named deployment, so I am not treating
them as evidence. The credible real-world adopter is **France Labs' Datafari** enterprise-search
product, which embeds ManifoldCF as its connector layer — a genuine commercial dependency, and a
reasonable proof that the framework works at mid-scale.

**Assessment:** proven to a few hundred thousand to low millions of documents, on PostgreSQL, with
active DBA attention. Nothing here suggests it cannot scale; nothing here demonstrates it scales without
babysitting.

### E4. Known problems with renames, moves, duplicates, re-crawl cost

I searched the ASF JIRA (project CONNECTORS) via the REST API. The most striking result is the
**absence** of tickets: a full-text search for "rename" returns 32 hits, none of which is about a
renamed *document* (they are about renaming projects, files in the build, connectors). There is no
duplicate-detection ticket. **Nobody has ever filed an issue asking ManifoldCF to survive a rename** —
because in ManifoldCF's model there is no such thing as "the same document under a new name" to ask
about. That is the clearest possible statement of the conceptual gap.

The one ticket that hits our exact scenario is **[CONNECTORS-1532 — "Moving a file outside of the job's
Paths is not the same as deleting it"](https://issues.apache.org/jira/browse/CONNECTORS-1532)**
(2018-09-19, Resolved/Fixed). Karl Wright's answer is the authoritative statement of the model:

> Folder specifications for a job are used only during seeding. Once a document has been discovered (at
> seeding time), it will remain in the queue until it is unable to be fetched, at which point it is
> removed. Since the folder specification is not used during processing, documents cannot be removed
> merely because their folder changed.
>
> The document *will* be removed when a complete job run is done (not a continuous job, and not a
> "minimal" run), because the document will be noted as not having been seeded or discovered and then,
> at the end of the run, it will be deleted.

Two things follow, and they are in tension:

1. **The reporter's Documentum setup is the one case where ManifoldCF *is* rename-durable** — Documentum
   supplies an immutable `objectId` (`090000018000f99a` in the transcript) and the connector uses it as
   the document identifier. A rename or move there does *not* change the identity. This is the honest
   counterexample to my A2/A3 verdict, and it proves the framework's abstraction can carry a stable id.
2. **But the same property immediately becomes a correctness bug:** because identity is decoupled from
   location, ManifoldCF cannot tell that the document left the crawl scope, and only a full re-seed
   (`Reset seeding` + complete run) reconciles it. Wright confirms continuous jobs never do this. The
   framework has no *concept* of location, so it can neither preserve it nor react to it changing.

So the real picture: **durable identity in ManifoldCF is a per-connector accident of what the repository
happens to expose, and where it exists, the framework has no machinery to exploit it.**

Other relevant tickets:
- **[CONNECTORS-1602](https://issues.apache.org/jira/browse/CONNECTORS-1602)** "Continuous crawling
  doesn't recrawl everything" (Resolved *Not A Problem*) — Wright: "MCF keeps crude statistics on how
  often the doc changes… if it does not change, the time is doubled until the next crawl, up to the
  maximum." Freshness in continuous mode is heuristic and unbounded-ish; a document that rarely changes
  may go a long time unchecked.
- **CONNECTORS-1497** "Re-index seeded modified documents when the re-crawl interval is infinity and
  connector model is MODEL_ADD_CHANGE" — filed 2018-02-26, **still Open** in 2026.
- **CONNECTORS-1562** "Documents unreachable due to hopcount are not considered unreachable on cleanup
  pass" — the reconciliation sweep has had real correctness bugs.
- **CONNECTORS-551** "Documents from Wiki and JDBC connectors are removed whenever the agents process is
  started when continuous crawling" — purgatory logic mis-deleting live documents.
- The end-user docs' remedy for any invalidation is brute force: the "Re-index all associated documents"
  button "will nullify the recorded versions of all documents currently indexed via a connection". That
  is a full re-extraction of the corpus, and it is the *sanctioned* way to recover.

---

## F. VERDICT

### F1. Does ManifoldCF solve durable file identity? **NO.**

Not "partially". The strongest single piece of evidence is the pair of facts that identity is
`hash(connector-chosen string)` scoped per output connection —

```java
// IncrementalIngester.java:2328
protected static String makeKey(String documentClass, String documentHash)
{ return documentClass + ":" + documentHash; }
```

— and that every shipped connector for a path-addressed store feeds that function the path:
`FileConnector.java:278` `new File(documentIdentifier)`; `DropboxRepositoryConnector.java:893`
`addDocumentReference(child.path, ...)`; `SharePointRepository.java:1289` slicing the path apart with
`substring`. Therefore rename = new key = delete + add. There is no alias table, no content digest, no
tombstone, no location history, and — decisively — **no derived-artifact store to protect** (§D1). The
framework holds version strings and URIs; the expensive work lives in Solr, and ManifoldCF's response to
a rename is `removeDocument(oldURI)` followed by a fresh add.

The lone qualification, from CONNECTORS-1532: where a repository exposes an immutable object id
(Documentum), the connector can use it and identity *is* stable — but the framework then has no notion
of location at all, so it cannot detect the move, cannot record the old path, and cannot reconcile
without a full re-seed. Stability by accident, unusable either way.

Scorecard against our thesis:

| requirement | ManifoldCF |
|---|---|
| Identity survives rename | No (path-keyed in every relevant connector) |
| Identity survives move | No |
| Identity survives provider migration | No — `dockey` embeds the identifier space |
| Folder rename is cheap | No — 1000 deletes + 1000 re-extractions |
| Deletes are tombstones | No — hard `DELETE` |
| Identical content processed once | No — no content hash anywhere |
| Location history | No |
| Content version history | No — one version string, overwritten |
| Derived artifacts stored and reusable | **No — no content store at all** |
| Incremental change detection | **Yes, and it's good** |
| Crawl scheduling / throttling / resumption | **Yes, and it's excellent** |

### F2. Could we use it instead of building? Could we use it as a component?

**Instead of building: no.** It is the wrong shape in three independent ways. (a) It has no durable
identity, which is our entire product thesis. (b) It stores no derived content — it is a pipe to a search
index, so "enrich locally and keep the enrichment" has nowhere to live; we would be building our store
anyway and ManifoldCF would only be feeding it delete+add churn. (c) Its output model assumes a search
index is the system of record, whereas our design makes *us* the system of reference.

**As a component — wrapping its connectors: tempting, and it fails on the facts.** The appeal is 25-odd
repository connectors for free. But:

- Our two v1 targets are precisely the two broken ones. The Dropbox connector speaks a **retired API**
  (v1, dead since Sep 2017). The SharePoint connector is **SOAP/Axis, capped at SharePoint 2016
  on-prem**, needs a server-side WSP for permissions, and SharePoint Online is officially out of scope.
  We would write both connectors ourselves regardless.
- The connectors are not extractable. `IRepositoryConnector` is inseparable from the framework: it emits
  through `IProcessActivity`/`ISeedingActivity` callbacks, expects `ingeststatus` behind
  `checkDocumentNeedsReindexing`, expects a `Specification` XML tree built by hand-written Velocity UI
  templates, and expects the connector-pool/throttling/`ServiceInterruption` machinery. Using one
  connector means running the whole application: JVM, PostgreSQL, Jetty, job scheduler, web UI.
- Cost of adoption ≈ cost of a new connector anyway: ~1,500–2,000 LOC of Java per connector (§D2),
  roughly half of it Velocity UI plumbing we'd have no use for.
- It would put us on a single-maintainer Java stack whose connector layer has been frozen since ~2018.

**The one component-shaped option worth naming:** run ManifoldCF as an *upstream event source* — a
custom output connector that POSTs `(documentIdentifier, versionString, URI, stream)` into our ingest
API, letting MCF handle scheduling, throttling and authority resolution while we own identity and the
derived store. Technically clean (writing an `IOutputConnector` is the easiest connector to write). But
it buys us only the connectors we can't use, at the price of a second stateful service and a second
database, and every event arriving is a path-keyed delete/add that our resolver must undo. **Not worth
it.** Take the ideas, not the code.

### F3. What it does better, and what a 2026 project should learn from a 2010 framework

This is the part to take seriously. ManifoldCF has been in production for 16 years and its scar tissue
is instructive.

**Genuinely better than a naive from-scratch design:**

1. **The three-way version string.** `lastversion` (repository) + `lasttransformationversion` (pipeline)
   + `lastoutputversion` (sink), any mismatch forcing reprocessing. This is the correct way to invalidate
   derived work when the *deriving code or config* changes, not just when the source changes. Our
   pipeline must version every enricher (model name, prompt version, chunker settings, Tika version) and
   store it beside each artifact, or we will silently serve stale embeddings after an upgrade. **Steal
   this.**
2. **Declared connector capability models.** `MODEL_ALL` / `MODEL_ADD` / `MODEL_ADD_CHANGE` /
   `MODEL_ADD_CHANGE_DELETE` / `MODEL_PARTIAL` / the `CHAINED_*` variants. Making the connector *declare
   what its enumeration guarantees* lets the framework choose a correct reconciliation strategy instead
   of assuming one. A connector with a real delta cursor should never be treated like one that can only
   list. **Steal this**, and make it a required field on our connector interface.
3. **Adaptive recrawl with interval doubling** and per-document scheduling bounds
   (`setDocumentScheduleBounds`, `jobs.intervaltime`/`maxintervaltime`/`expirationtime`). Crude change
   statistics per document, backing off on stable documents. Cheap and effective.
4. **Throttling as a first-class, per-bin concept.** `getBinNames(documentIdentifier)`, `docbins`,
   `throttlespec` — throttle per host / per server / per share, not globally. This is the thing every
   first-generation crawler gets wrong and then gets banned for. `ServiceInterruption` as a distinct
   exception type from a real error, with a retry-after, is likewise exactly right.
5. **The purgatory state machine.** Even though we don't need set-difference reconciliation as our
   primary path, we need it as a *repair* path (drift, missed events, provider cursor loss). The
   PENDING/PENDINGPURGATORY/PURGATORY/BEINGCLEANED design — including the crash-recovery rule that
   PENDING/ACTIVE rows are discarded on restart while PENDINGPURGATORY/ACTIVEPURGATORY are demoted to
   PURGATORY — is a well-worn solution to resumable reconciliation. Read `JobQueue.java:88-113` before
   designing ours.
6. **Security trimming as a separate connector type.** Authority connectors resolve a user to access
   tokens at *query* time, with `GLOBAL_DENY_TOKEN = "DEAD_AUTHORITY"` as the fail-closed default when an
   authority is unreachable. Fail-closed-by-default on ACL resolution is a correctness property we should
   copy verbatim.
7. **Carrydown and components.** `carrydown` (metadata inherited parent→child at discovery time) and the
   component model — "*A component is what is actually indexed, which means that each component has its
   own identifier, data, metadata, access tokens, and URI*" — is a good precedent for our
   document→chunk/page/attachment decomposition, including `retainDocument`/`retainAllComponentDocument`
   so unchanged components aren't needlessly re-derived.
8. **The churn warning is a design principle.** From the `deleteDocument` javadoc: hard-deleting without
   recording state "*can lead to "churn", whereby the same document is queued, processed, and removed on
   subsequent crawls*". Their fix (`noDocument()` — remember the version, index nothing) is exactly the
   shape of a tombstone, arrived at for performance reasons rather than semantic ones. We should build
   the semantic version and get the performance for free.

**Warnings to heed:**

- **Don't put the crawl queue in your main relational DB without a plan.** ManifoldCF's scaling wall is
  PostgreSQL: mandatory `VACUUM FULL`, dead-tuple degradation, 76-second query plans (CONNECTORS-678,
  Won't Fix), deadlocks, thread-count/pool-size formulas. High-churn queue tables and durable metadata
  want different storage.
- **Don't let the connector own the UI.** ManifoldCF's ~2,000 LOC per connector is mostly Velocity
  templates. A declarative config schema with a generic renderer would have cut every connector in half
  and is likely why the connector set froze.
- **Never make identity connector-defined and unconstrained.** This is ManifoldCF's original sin and the
  root of everything in §A. Our connector interface must *require* a stable provider id, with an explicit
  fallback strategy (content hash + path heuristics) that is recorded as such, so we always know whether
  a given document's identity is authoritative or inferred.
- **Design for a provider change feed from day one.** ManifoldCF's `lastSeedVersion` cursor is a
  retrofit onto a polling architecture, and the default connector model is still "re-enumerate
  everything, every time". Dropbox `/files/list_folder/continue` and Graph `delta` both give stable ids
  *and* rename/move/delete events. Building on those makes the folder-rename test a row update instead
  of a partial re-crawl.

---

## Bottom line

ManifoldCF is the closest architectural relative and it is **not** a substitute. It solved the
*scheduling, throttling, incremental-detection and security-trimming* problem for enterprise search in
2010, and solved it well enough that the answers are still worth copying. It never attempted durable
identity, stores no derived artifacts, hard-deletes, and cannot dedupe. Its two connectors we would
actually need (Dropbox, SharePoint Online) are respectively non-functional and out of scope, so even the
"wrap the connectors" escape hatch is closed.

**Our project is not redundant.** But a from-scratch design that ignores §F3 will spend two years
rediscovering ManifoldCF's answers to the problems ManifoldCF *did* solve.

---

*Sources: source clone of [github.com/apache/manifoldcf](https://github.com/apache/manifoldcf) at
`35b3ce68` (2026-08-06); [manifoldcf.apache.org](https://manifoldcf.apache.org/en_US/index.html);
[writing repository connectors](https://manifoldcf.apache.org/release/release-2.28/en_US/writing-repository-connectors.html);
[performance tuning](https://manifoldcf.apache.org/release/release-2.28/en_US/performance-tuning.html);
[end-user documentation](https://manifoldcf.apache.org/release/release-2.28/en_US/end-user-documentation.html);
[CONNECTORS wiki FAQ](https://cwiki.apache.org/confluence/display/CONNECTORS/FAQ);
ASF JIRA project [CONNECTORS](https://issues.apache.org/jira/browse/CONNECTORS) (queried via REST API),
notably [CONNECTORS-1532](https://issues.apache.org/jira/browse/CONNECTORS-1532),
[CONNECTORS-1133](https://issues.apache.org/jira/browse/CONNECTORS-1133),
[CONNECTORS-1602](https://issues.apache.org/jira/browse/CONNECTORS-1602);
[Dropbox API v1 shutdown](https://dropbox.tech/developers/api-v1-shutdown-details).*
