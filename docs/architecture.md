# Architecture

> **Status (Nov 2026):** describes the code as it is — identity engine,
> registry, connectors, processing DAG, layering rule — and that code is the
> foundation we keep. Planned parts written for the earlier enterprise framing
> are **superseded** by [VISION.md](../VISION.md) and
> [core-design.md](core-design.md): Dropbox/SharePoint first, webhook ingress,
> Celery/MinIO, local-AI-only, and the retrieval/MCP layers (§4.7, §7, §11).

Companion to [VISION.md](../VISION.md). The vision says *what* and *why*; this
says *how the pieces fit* and, for each piece, what it is deliberately not
allowed to know.

Two claims this document is built to support:

1. **Adding a provider is cheap.** Six methods and a capability declaration,
   with no change anywhere else.
2. **Adding intelligence is cheap.** One processor class declaring its
   dependencies, with no change anywhere else.

Everything below exists to keep those two claims true as the system grows.

---

## 1. Principles

Each principle is stated with the consequence that makes it load-bearing,
because a principle with no consequence is decoration.

**P1 — Identity is independent of path, name, and provider.**
*Consequence:* enrichment attaches to a platform-issued `document_id`, never a
filename. A rename cannot destroy work.

**P2 — Providers differ; the core must not.**
*Consequence:* provider asymmetry is absorbed at exactly one place (the
identity engine), driven by a declared capability set. No `if source ==
"dropbox"` anywhere else in the codebase.

**P3 — Separate "the object changed" from "the bytes changed".**
*Consequence:* only content changes may trigger reprocessing. Renames and moves
are bookkeeping and must never reach a processor.

**P4 — Derived work is a pure function of content.**
*Consequence:* artifacts key on `content_hash + processor + version + config`,
not on documents. Duplicates — including across providers — are free.

**P5 — Nothing is destroyed.**
*Consequence:* deletions are tombstones, locations are append-only history,
versions accumulate. The system can answer questions about the past.

**P6 — Everything is an event.**
*Consequence:* the canonical event stream is the integration point for
downstream systems, not the tables.

**P7 — Components are kept ignorant on purpose.**
*Consequence:* the dependency rule in §3 is enforced by a test, not by
convention.

---

## 2. Layer map

```
   ┌───────────────────────────────────────────────────────────────┐
   │  EXTERNAL              Dropbox · SharePoint · Confluence      │
   │                        WebDAV · SFTP · S3 · local folder      │
   └───────────────────────────────┬───────────────────────────────┘
                                   │  provider-native protocols
   ┌───────────────────────────────▼───────────────────────────────┐
   │  LAYER 1   CONNECTORS                        [connectors/]    │
   │            Six methods + declared capabilities.               │
   │            Enumerate, diff, fetch, emit. No identity claims.  │
   └───────────────────────────────┬───────────────────────────────┘
                                   │  ChangeBatch
                                   │  (SourceObservation, SourceDeletion)
   ┌───────────────────────────────▼───────────────────────────────┐
   │  MEMBRANE  IDENTITY ENGINE                     [identity.py]  │
   │            Resolves raw observations into canonical identity.  │
   │            The only provider-asymmetry-aware component.        │
   └───────────────────────────────┬───────────────────────────────┘
                                   │  DocumentEvent
                                   │  (Created/Renamed/Moved/ContentChanged/…)
   ┌───────────────────────────────▼───────────────────────────────┐
   │  LAYER 2   CANONICAL REGISTRY                    [registry/]  │
   │            documents · locations · versions                    │
   │            content_objects · derived_artifacts · events        │
   └───────────────────────────────┬───────────────────────────────┘
                                   │  content hashes
   ┌───────────────────────────────▼───────────────────────────────┐
   │  LAYER 3   PROCESSING                        [processing.py]  │
   │            Processor DAG, cached by content hash.              │
   │            Extraction · OCR · summary · PageIndex · embeddings │
   └───────────────────────────────┬───────────────────────────────┘
                                   │
   ┌───────────────────────────────▼───────────────────────────────┐
   │  LAYER 4   RETRIEVAL                          [retrieval/]    │
   │            Two-level search. Planned — M3.                     │
   └───────────────────────────────┬───────────────────────────────┘
                                   │
   ┌───────────────────────────────▼───────────────────────────────┐
   │  SURFACES  REST/OpenAPI · MCP · CLI                           │
   │            Thin adapters over one service layer.               │
   └───────────────────────────────────────────────────────────────┘

   ORCHESTRATION  [sync.py] — the only place the layers meet.
```

---

## 3. The dependency rule

This is the mechanism that keeps the diagram honest. Each component may import
only from those listed:

| Component | May import | Deliberately cannot see |
|---|---|---|
| `events` | *nothing* | everything |
| `credentials` | *nothing* | the registry, documents |
| `secrets` | *nothing* | the registry, **and connectors** — a connector receives a resolved value, it never goes looking |
| `access` | `registry` | connectors, HTTP — app tokens and grants are policy, usable from the CLI without the web stack |
| `extraction` | `events`, `registry`, `access` | connectors, HTTP — it is handed a content loader and never reaches storage itself |
| `connectors/` | `events`, `credentials` | **the registry** |
| `registry/` | `events` | identity, processing, connectors |
| `identity` | `events`, `registry` | **connectors**, processing |
| `processing` | `events`, `registry` | connectors, identity |
| `retrieval/` | `events`, `registry` | connectors, identity |
| `sync` | `events`, `registry`, `identity`, `processing`, `connectors.base` | any *concrete* connector |
| `api`, `mcp` | `events`, `registry`, `sync`, `processing`, `retrieval`, `credentials`, `secrets`, `access`, `extraction`, `connectors.factory` | identity, concrete connectors |
| `cli` | as `api`, plus `connectors`, `jobs`, `supervisor` | identity |
| `env` | *nothing* | everything — it is read once, at an entrypoint |
| `web/` (not Python) | `/api` over HTTP | the entire source tree — it cannot import anything |

Enforced by [`tests/test_layering.py`](../tests/test_layering.py), which fails
the build on violation. Two rules there deserve their reasoning stated:

**Connectors must not import the registry.** A connector that can see the
registry will start resolving identity, and then every new provider costs a
project instead of a weekend. When a connector genuinely needs durable state
(§4.2), it gets its own namespaced store, not the registry.

**The identity engine must not import connectors.** It operates on
`SourceObservation` and a `Capabilities` value. It cannot know which provider
produced them, which is what makes it testable against a fake and correct
against a real one.

**`sync` may depend on `connectors.base` but never on a concrete connector.**
The orchestrator takes a connector as an argument; it does not choose one.

---

## 4. Components

### 4.1 Connector — Layer 1

> Speak one provider's dialect. Make no claims about identity.

**Interface** (`connectors/base.py`) — the entire surface a new provider
implements:

```python
kind: str                                         # "dropbox", "sharepoint", …
capabilities -> Capabilities                      # declared once
list_changes(cursor: dict | None) -> ChangeBatch  # the only stateful method
get_object(object_id)    -> SourceObservation | None
get_content(object_id)   -> bytes
get_metadata(object_id)  -> dict
get_permissions(object_id) -> dict | None
resolve_path(object_id)  -> str | None
```

`object_id` is the connector's **addressing key** — the provider's stable id
where one exists, otherwise the path. `SourceObservation.address` computes it,
so callers never branch on capability.

**Reasoning.** This is the platform's only contract with the outside world.
Everything else in the system is provider-agnostic *because* this boundary is
narrow. The methods were chosen so that any source able to (a) enumerate
objects, (b) hand over bytes, and (c) expose some change signal can be a
connector — a real change feed, or merely ETag/mtime for scan-based
reconciliation.

**`get_content` may return an exported representation, not the original
bytes.** Google Docs and Dropbox Paper have no native downloadable form.
Callers must not assume round-trip fidelity.

**Capabilities.** Three axes, each with a specific downstream consequence:

| Axis | False means |
|---|---|
| `stable_object_id` | identity resolution falls back to hash-based pairing |
| `change_feed` | every sync is a full snapshot; deletions come from set difference |
| `hash_without_download` | content-change detection may need to fetch bytes |
| `permissions` | ACLs unavailable; access control must come from elsewhere |

`Capabilities.tier` collapses these to 1 (all present — thin translation),
2 (partial), or 3 (none — full heuristic machinery). The engine always reads the
individual axes; tier is only internal shorthand.

**Do not surface the tier number as a headline.** It reads as a quality ranking
of the connector when it is a statement about the provider's API, and it hides
the only thing worth knowing — *which* axes are missing. Nextcloud is the
instructive case: it has durable file ids but no change feed and no listing
hashes, so "tier 2" conveys nothing while "identity is exact, change detection
costs a read" is directly actionable. The inspector therefore states the
consequence of each axis and keeps the number in a definition.

**Non-obvious but important:** capability is declared *per connector* while
some providers vary *per object* — Dropbox reports `content_hash` for ordinary
files but not for Paper docs. The connector declares the guarantee it can
always keep, and populates `content_hash` opportunistically when it can. The
engine treats a present hash as authoritative and falls back when absent.

### 4.2 ConnectorState — provider bookkeeping

> Durable scratch space for a connector's own quirks. Not identity.

```python
registry.connector_get(source_id, key)  -> dict | None
registry.connector_put(source_id, key, value)
registry.connector_delete(source_id, key)
```

**Reasoning.** Research on both target providers forced this. Two connectors
need durable state that is emphatically *not* identity:

- **Dropbox** tombstones carry a path and **no object id** (and no
  file-vs-folder discriminator), so the connector needs its own
  `path → (id, kind)` index to say what was deleted.
- **Graph's** delta feed omits `parentReference.path` entirely and does not
  re-emit descendants on a folder rename, so the connector must maintain an
  `id → (parent_id, name)` tree just to *materialise a path at all*.

Without a home for this, the state ends up in the canonical registry, where it
masquerades as identity and rots the model. Note the deliberate asymmetry: the
`Registry` class *exposes* these accessors, but connectors reach them through
whatever the orchestrator passes in — the connector package still never imports
`kb.registry` (enforced by test).

### 4.3 Identity engine — the membrane

> Decide whether this event is DOC-123 moving, or a delete plus a new file.

**Interface** (`identity.py`):

```python
IdentityEngine(registry, source_id, capabilities, hasher=None)
    .apply(batch: ChangeBatch) -> list[DocumentEvent]
```

**Reasoning — why it is a distinct component.** This is the piece comparable
tools skip, and the reason the product exists. It is separate from both
neighbours because:

- It cannot live in the connector: resolution needs the registry's *history*,
  and giving every connector that dependency destroys the cheap-provider
  property.
- It cannot live in the registry: it is *policy*, not persistence. The registry
  should have no opinion about what a vanished path means.

**Batch-oriented, not event-at-a-time.** Move detection on a provider without
stable ids requires seeing a vanished path and a new path *together*. An
event-at-a-time interface makes the tier 3 case unimplementable, so the batch
is the unit.

**The `hasher` callback.** When the engine needs a content hash the connector
did not supply, it calls back to fetch and hash. This keeps expensive I/O an
*explicit, injected decision* rather than something buried in a data access
layer — and it is called only after cheap metadata already suggested a change.

**Resolution order** (seven phases, in `apply`):

| Phase | Does | Why here |
|---|---|---|
| 0 · folders | track folder identity; expand subtree moves | providers emit **one** entry for a folder rename and **nothing** for descendants |
| 1 · resolve | match observations to documents by id, else by path | cheap, exact where possible |
| 2 · absence | determine which known documents are missing | snapshot → set difference; delta → tombstones |
| 3 · pairing | pair vanished against new by content hash | **must precede** 5 and 6 or a move becomes delete + create |
| 4 · reconcile | emit Renamed / Moved / ContentChanged / Unchanged | |
| 5 · create | new, or restore from a tombstone | tombstone check first, or a re-upload mints a new identity |
| 6 · delete | tombstone whatever remains | last, so pairing has had its chance |

**Tombstone resolution has three readings**, tried in order: by object id, by
document path, then as a *folder* whose entire subtree is gone. This exists
because Dropbox's `DeletedMetadata` carries neither an id nor a type tag — the
least informative event any provider emits.

**Known, tested limitation.** On a tier 3 provider, a file edited *and* moved
within one scan window matches neither path nor hash, so it degrades to
delete + create. This is the argument for tier 1 providers, and it is a
documented tested behaviour rather than a surprise.

### 4.4 Canonical registry — Layer 2

> Persist identity, location history, content versions, and derived artifacts.

```
Source ──┬── Document ──┬── DocumentLocation   (append-only; one current)
         │              └── DocumentVersion ───┐
         ├── SourceFolder                      │
         └── ConnectorState                    ▼
                                        ContentObject ── DerivedArtifact
                                        (dedup by hash)   (cache by hash +
                                                           processor identity)
DocumentEventLog — the canonical stream
```

**Reasoning per table:**

| Table | Exists because |
|---|---|
| `documents` | durable identity, decoupled from every mutable attribute (P1) |
| `document_locations` | append-only, so "where did it go?" is answerable (P5) |
| `document_versions` | new row only when bytes change, separating P3's two notions |
| `content_objects` | dedup unit; the join point that makes P4 work |
| `derived_artifacts` | keyed on **content hash, not document** — the single decision that makes renames, moves, and cross-provider duplicates free |
| `document_events` | P6's integration point |
| `source_folders` | folders are **not** documents (no content, no version, no artifacts) but their identity must be tracked, or a folder rename orphans every descendant |
| `connector_state` | §4.2 |
| `hash_ledger` | a **cache**, not a fact: the content hash of each file at its current etag, so an interrupted scan does not re-download what it already read (§4.6). Dropping the whole table costs bandwidth and nothing else |

**The load-bearing indirection.** `DerivedArtifact` has a foreign key to
`content_objects`, not to `documents`. Everything expensive therefore survives
any amount of path churn, and identical bytes anywhere in any provider share
one set of outputs. If you change one thing in this schema, change something
else.

**Why `SourceFolder` is not a `Document`.** Folders have no content, no
version, and no intelligence. Conflating them would leak a
`WHERE is_dir = false` predicate into every query in the system.

### 4.5 Processing framework — Layer 3

> The core knows: *a new content version exists; which processors want it?*

**Interface** (`processing.py`):

```python
class Processor(Protocol):
    name: str; version: str; artifact_type: str
    requires: tuple[str, ...]          # artifact types, forming a DAG
    config: dict | None
    def run(self, ctx: ProcessingContext) -> dict: ...

ProcessingService(registry, processors).process(content_hash, load_content, mime_type)
    -> ProcessingResult(computed=[…], reused=[…], skipped=[…])
```

**Cache key:** `content_hash + processor + processor_version + config_hash`.

**Reasoning.** The platform must not know what a vector or a PageIndex tree is.
Declared dependencies rather than a hardcoded pipeline buy three properties:

- bump the summariser's `version` → summaries recompute, **OCR does not**;
- the same bytes from a second provider → everything is a cache hit;
- a new processor is one class, added to a list.

`ProcessingResult` distinguishing `computed` from `reused` is not diagnostics —
it is how the caching claim is *asserted in tests*.

**Current processors are stubs** (naive text extract, first-line summary).
Docling, Tika, OCR, Whisper, and the local LLM slot in behind this same
interface without the framework changing. M1's job was proving the semantics,
not the quality of the intelligence.

### 4.6 Sync orchestrator

> The only place the layers meet. Kept small on purpose.

```python
SyncService(session_factory)
    .register(connector, source_id, name)
    .sync(connector, source_id, process=True) -> SyncReport
```

`REPROCESSING_EVENTS = {CREATED, CONTENT_CHANGED}` is where P3 is mechanically
enforced. A rename cannot reach a processor because it is not in that set.

**Three stages, three transaction shapes.** A first scan over a real corpus
runs for hours, and things that run for hours get killed — a laptop sleeps, a
reloader restarts, someone hits Ctrl-C. "Resumable" and "correct" pull in
opposite directions here, so each stage commits differently:

| Stage | Commits | Because |
|---|---|---|
| 1. Hashing | one file at a time, into `hash_ledger` | the only stage that moves bytes, and the only expensive one. An interruption must not throw away a download |
| 2. Identity | once, all or nothing | deletions are inferred from **absence**, so half a listing would tombstone documents that are merely in the half we never reached. Partial identity is not progress, it is corruption |
| 3. Processing | per document | artifacts are keyed by content hash, so each one stands alone |

Stage 2 stays atomic and is cheap once stage 1 has run, because nothing in it
needs the network. A pass therefore loses at most one document's worth of work,
and never re-reads a file whose etag has not moved.

**Processing is reconciled, not queued.** Stage 3 runs after stage 2 commits, so
an interruption there leaves documents recorded but unprocessed — and the next
pass sees no change to trigger them. The driver is therefore the *gap*: which
active documents lack an expected artifact, unioned with what actually changed
in this pass. A work queue would need its own durability story; asking what is
missing needs none, and additionally repairs artifacts lost to a bug, a manual
delete, or a processor added after the fact.

**Still replayed at least once.** The cursor commits with the identity
transaction, so a crash mid-pass replays that batch rather than skipping it.
Providers duplicate entries in delta feeds anyway, so the pipeline must be
idempotent regardless — at-least-once is the honest contract.

**Known waste.** Within one pass the processors re-download content that stage 1
has already read, so a first scan costs roughly two reads per file rather than
one. Artifacts are keyed by content hash and need no document, so the fix is to
process while the bytes are in hand; the count is pinned in
`tests/test_webdav.py` so it moves visibly when that lands.

### 4.7 Retrieval — Layer 4 (planned, M3)

Two levels, per the vision: document-level (title, summary, entities, category
+ summary embedding) narrows to ~10 candidates; within-document (PageIndex tree
or section chunks) locates the passage. Deliberately *not* one large chunk
collection.

Depends on `events` and `registry` only — it is a reader of the spine, and the
spine has no idea it exists.

### 4.8 Surfaces

**The inspector** (`api/`) is the first one built, and deliberately so: before
adding retrieval or plugins, an operator needs to see what the platform thinks
is true. It answers two questions — *what is configured?* and *what is being
tracked?*

Its write surface is deliberately narrow, and worth stating precisely:

- **Writable:** source configuration. Create, edit, delete a source; store its
  credential; probe it; trigger a scan.
- **Not writable, by construction:** documents, locations, versions, content
  objects, derived artifacts, the event log. No endpoint can create, edit or
  fabricate a fact about the corpus. The registry is written only by the
  identity engine, in response to what a source actually reported — which is
  what makes the event log trustworthy.
- **Never writable:** the sources themselves. Every connector is read-only
  against its provider; no code path writes to Nextcloud, an NFS mount, or
  anything else we index.

So "scan now" is a write, and the only thing it can cause is observation.
[`tests/test_api.py`](../tests/test_api.py) enumerates the app's routes and
fails on any non-GET outside `/api/sources`, so widening this is a deliberate
act rather than a drift.

Three further properties worth stating:

- **It never returns a secret.** Source config stores credential *references*
  (`client_secret_ref: "env:KB_..."`), and the inspector reports the reference
  and whether it resolves — never the value. A secret pasted inline is redacted
  *and* reported as a misconfiguration, because a secret in a config row is in
  the database and in every backup.
- **Colour encodes cost.** The register renders events by expense: amber for
  renames and moves (bookkeeping), indigo for content changes (processors ran),
  teal for restores and deduplication (work reused), rose for tombstones. The
  table therefore teaches P3 rather than merely listing rows.
- **`/api/processors` is the plugin seam.** Registered processors report their
  dependencies and their coverage over the corpus, so a vector-store or
  PageIndex plugin becomes observable the moment it registers — including
  artifacts left behind by a processor that is no longer registered.

**The UI is a separate application** (`web/`), not a template. It is a Vite +
Svelte build with its own dependencies and its own build step, and it reaches
the platform only over HTTP — the same public endpoints a script or an MCP
server uses. That boundary is the point: a UI that could import Python would
accumulate privileges no other client has, and every one of those privileges
would be invisible in the API's own contract. The rule is one-directional and
absolute:

- The frontend may know `/api` URLs and JSON shapes. Nothing else.
- The backend may serve the built bundle. It may not import from it, generate
  it, or require it to exist — `api/web.py` locates a build or explains how to
  make one, and the API is fully functional either way.

In development the two run separately (Vite on 5173 proxying `/api` to the
Python process), which keeps the coupling honest: if the UI ever needed
something the API does not expose, that shows up immediately as a missing
endpoint rather than as a quietly privileged template.

REST/OpenAPI is the contract; MCP is a thin adapter over the **same service
layer**, not a parallel implementation. FastAPI emits the OpenAPI spec that
Open WebUI's tool-server integration consumes, and MCP is a small adapter on
top. Two protocols, one implementation.

The CLI already demonstrates the property: it is a thin adapter over
`SyncService` and `Registry`, and nothing in `identity.py` or `registry/` knows
that HTTP or a terminal exists.

---

## 5. Contracts in full

### 5.1 Connector → Identity engine

```python
ChangeBatch(
    observations: list[SourceObservation],
    deletions:    list[SourceDeletion],
    cursor:       dict | None,
    is_full_snapshot: bool,
    has_more:     bool,
)

SourceObservation(
    path, name,
    source_object_id = None,   # provider's stable id, when it has one
    is_dir = False,
    size = None, mime_type = None, modified_at = None,
    etag = None,               # provider version marker: rev / cTag / ETag
    content_hash = None,       # when obtainable without undue cost
    extra = {},                # provider-native passthrough
)

SourceDeletion(source_object_id = None, path = None)   # both nullable
```

**Obligations on the connector:**

1. **Drain fully before returning.** A move arrives as a deletion plus an
   observation with no ordering guarantee. Splitting the pair across batches
   produces a phantom delete. Return them in one `ChangeBatch`.
2. **Set `is_full_snapshot` honestly.** It is how the engine learns to derive
   deletions by set difference — required after a Dropbox cursor `reset` or a
   Graph `410 resync`, both of which are normal operation, not error paths.
3. **Emit folder observations** (`is_dir=True`) whenever folder identity is
   available. Without them, subtree moves cannot be detected.
4. **`cursor` is structured and opaque.** The platform stores and returns it
   and never interprets it. It is a dict because Graph's delta token is *per
   drive* (and library creation appears in no drive's delta at all), and
   Dropbox needs one per namespace once a team space exists. A single string
   cannot express that.

### 5.2 Identity engine → Layer 2

```python
DocumentEvent(type, document_id, source_id,
              path, previous_path, version_id, content_hash, detail)

EventType: Created · Renamed · Moved · ContentChanged
           Deleted · Restored · DuplicateLinked · Unchanged

REPROCESSING_EVENTS = {Created, ContentChanged}   # the only expensive ones
```

Every event is persisted to `document_events`. Downstream systems subscribe to
this stream rather than polling tables (P6).

---

## 6. Control flow — one sync pass

```
 1. read Source.cursor
 2. connector.list_changes(cursor) ────────────► ChangeBatch
 3. IdentityEngine.apply(batch)
      phase 0  folder identity; subtree rebase   ─► Moved × N descendants
      phase 1  resolve by id, else by path
      phase 2  compute absent set
      phase 3  pair vanished ↔ new by hash       ─► Moved  (tier 3)
      phase 4  reconcile matched                 ─► Renamed / Moved /
                                                    ContentChanged / Unchanged
      phase 5  create or restore                 ─► Created / Restored /
                                                    DuplicateLinked
      phase 6  tombstone the remainder           ─► Deleted
 4. persist events to document_events
 5. save cursor
 6. for events in REPROCESSING_EVENTS:
      ProcessingService.process(content_hash, …)  ─► computed / reused
 7. commit  (batch + events + cursor + artifacts, one transaction)
```

Step 6's guard is the whole point: a rename passes through steps 1–5 and 7 and
never touches step 6.

---

## 7. Runtime topology

One codebase, one image, several entrypoints. **Not microservices** — the
identity engine and the registry are transactionally coupled by design, so
that would be exactly the wrong seam.

| Process | Shape | Scales with |
|---|---|---|
| `kb-api` | FastAPI, stateless | query volume |
| `kb-webhook` | HTTP ingress: validate, enqueue, return | notification volume |
| `kb-sync` | long-lived loop per source; owns the cursor | number of sources |
| `kb-worker` | queue consumer; runs the processor DAG | corpus size / CPU-GPU |
| `kb-scheduler` | reconciliation scans, summary refresh | fixed |

**The API never syncs inline.** It enqueues and returns `202`. Sync is a
stateful loop that may run for minutes; processing may want a GPU. Neither
belongs behind a request handler.

**An HTTP ingress is mandatory even with no public API,** because Dropbox and
Graph push change notifications to a public HTTPS endpoint. Both enforce hard
response deadlines — Graph marks an endpoint "drop" and discards notifications
if >15% of responses exceed 10s — so the webhook handler must validate,
enqueue, and return. It must never call a provider.

**Per-source serialisation is required, not optional.** Dropbox explicitly
rate-limits concurrent `list_folder`/`continue` calls with the same parameters
for the same user; the fix is a lock, not a retry. Graph throttling must pause
*every* worker for that tenant, not just the caller that got the 429.

**Reference deployment:** Postgres (registry, FTS, pgvector), Redis (queue),
MinIO (derived artifact cache), Ollama (LLM + embeddings), Docling
(extraction), a single TLS-terminating ingress. Development runs on SQLite with
no infrastructure at all, which is why the core is testable in 0.4 seconds.

---

## 8. Extension points

| To add… | Touch only | Do not touch |
|---|---|---|
| a storage provider | one file in `connectors/` | anything else |
| an intelligence step | one `Processor` class | the framework |
| a retrieval strategy | `retrieval/` | the registry schema |
| a surface (REST, MCP, UI) | an adapter over `sync` + `registry` | identity, connectors |
| a credential backend | `credentials.py` (`CredentialRef.resolve`) | anything that stores one |

If a change requires touching more than its column, either the change is
genuinely architectural or a boundary is wrong. Both are worth stopping for.

---

## 9. Deliberately absent

| Not here | Because |
|---|---|
| a vector database | Postgres + pgvector until measurement says otherwise |
| a graph database | relationships live in Postgres; Neo4j is not needed for v1 |
| write access to sources | read-only; a reviewed write-back is a much later option |
| LLM calls in the core | processors call models; the platform knows nothing about them |
| provider branching outside connectors | absorbed by the capability model (P2) |
| chunking as a core concept | a processor concern; PageIndex may replace it entirely |
| `tenant_id` | single-tenant today — see the open question below |

---

## 10. Decision log

| Decision | Alternative rejected | Reason |
|---|---|---|
| Identity engine on the Layer 2 side | resolution inside each connector | needs registry history; would make every provider expensive |
| Artifacts key on content hash | foreign key to document | renames, moves, and cross-provider duplicates become free |
| Folders tracked, never documents | folders as `Document` rows | avoids `is_dir` predicates leaking into every query |
| Batch-oriented resolution | event-at-a-time | tier 3 move detection needs both halves at once |
| Structured cursor | single opaque string | Graph's token is per-drive; Dropbox needs per-namespace |
| `ConnectorState` separate from registry | provider bookkeeping in registry tables | keeps scratch state from masquerading as identity |
| Modular monolith | microservices | identity + registry are transactionally coupled |
| REST as contract, MCP as adapter | parallel MCP implementation | one implementation, two protocols |
| SQLite dev / Postgres prod | Postgres everywhere | zero-infrastructure tests; nothing in M1 needs pgvector |
| Stub processors in M1 | wire Docling + Ollama first | M1 proves semantics; quality is M2 behind the same interface |

**Open question, worth deciding before it gets expensive.** Multi-tenancy is
schema-affecting. If SaaS is ever plausible, `tenant_id` belongs on `sources`,
`documents`, and `derived_artifacts` now, defaulted to one tenant — retrofitting
it across history tables is painful. Note the wrinkle: content-hash dedup
*across* tenants is a data-leak vector, so the artifact cache key would have to
become tenant-scoped, forfeiting the cross-tenant dedup win. Better decided
deliberately than discovered.

**Security note, not a hardening task.** The API serves summaries and extracted
text of confidential documents. Derived artifacts are as sensitive as the
originals and live in the same trust boundary. An unauthenticated `kb-api` is a
document-exfiltration endpoint.

---

## 11. Provider notes

Full findings: [`archive/research/dropbox.md`](archive/research/dropbox.md),
[`archive/research/sharepoint.md`](archive/research/sharepoint.md). The constraints that shaped
the architecture above:

**Dropbox** — tier 1. Stable ids across rename and move; real delta cursor;
locally computable `content_hash`; longpoll and webhooks. Sharp edges:
`DeletedMetadata` has **no id and no type tag**; a move is delete + add with
**no ordering guarantee**; **case-only renames emit nothing at all**; cursor
`reset` makes periodic full re-crawls permanent; Paper and Google Docs have no
`content_hash` and need `/files/export`. Team spaces require a path-root header
or you silently see only the member folder.

**SharePoint / Graph** — tier 1 with a caveat that matters: `driveItem.id` is
unique only **within a drive**, so identity is `(driveId, itemId)`, and a move
between libraries mints a new id **with no correlation key** — it is
indistinguishable from data loss plus new data. Delta **never returns a path**,
so path materialisation is mandatory connector work. Only `quickXorHash` is
available (`sha256Hash` is documented as unsupported). Permissions cost 5
resource units each, and faithful permission-change tracking requires
`Sites.FullControl.All` — a read-only connector asking for full control, which
is a security conversation rather than a technical one.
