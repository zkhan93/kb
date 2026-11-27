# Playbook: what makes this work, and what to reuse

> **Status (Nov 2026):** written for the earlier framing — an enterprise
> search product over investor documents in Dropbox. The engineering lessons
> (Part 2), provider traps (Part 3) and open defects (Part 5) still apply. The
> product priorities in Part 1 do not: for what kb is now, read
> [VISION.md](../VISION.md). Note one reversal: the queue moves *into*
> Postgres at household scale (Tier C row), deliberately.

Distilled from ~16,000 lines of adversarial research across twenty-plus
products, two provider APIs, and six sync engines
([`archive/research/`](archive/research/)). This document is the *transferable* part: the
features that decide whether the product succeeds, and the engineering lessons
that outlive it.

Two rules for reading it. Every feature names the failure it prevents, because
a feature with no named failure is a preference. Every lesson names the system
that taught it, because an unattributed principle is folklore.

---

# Part 1 — Features that decide success

Ranked by how much of the product dies without them.

## Tier A — the defensible core

These three are the product. Research verified them **absent from every one of
twenty products surveyed**, by schema enumeration rather than keyword search.

### A1. Identity independent of path, name, and provider

Every derived artifact hangs off a platform-issued id, never a filename.

*Prevents:* a rename discarding every summary, embedding, and page index
derived from a file. *Evidence:* Nextcloud's own admin manual on out-of-band
renames — *"all shares, tags, comments, and activity history … permanently
deleted … that metadata loss is unavoidable."* Quivr built this module, hit
exactly these failures in production (#3302 no tombstone, #3188 duplicates),
and **deleted it**.

*Status:* built, tested at both capability extremes.

### A2. History as a queryable surface

Append-only location history, accumulating content versions, tombstones instead
of deletes.

*Prevents:* being unable to answer "where did that lease go?", "what did this
say before?", "what has this document been called?" *Evidence:* the one value
in the whole survey that **does not fall with inference prices**. Microsoft's
`externalItem` has four properties. Every "version" match in Google's Discovery
Engine API refers to *model* versions. Zero of twenty products have both an
external-provider cursor and tombstones with history.

*Status:* built. Locations, versions, and the event log are all queryable.

### A3. Derived work keyed by content, not by document

`content_hash + processor + processor_version + config_hash`.

*Prevents:* recomputing an expensive artifact after a rename, or for the same
bytes arriving from a second provider. *Evidence:* Alfresco's staleness check is
named `cm:contentHashCode` and hashes `contentUrl + mimetype`, where contentUrl
embeds a per-file GUID — so byte-identical content gets two transform runs.
CMIS §2.1.4.2 defines renditions as *"specific to the version of the
document"*: the standard **cannot express** content-addressed derived work.

*Why nobody had it:* the only question worth asking used to be *"is this
stale?"*, never *"has anyone already computed this?"* Nuxeo content-addressed
its binary store (bytes were expensive) but not its conversions (compute was
cheap). LLM extraction inverted that in 2023.

*Status:* built.

## Tier B — correctness between crawls

Where the incumbents publish their own failures. This is the second thing that
survived adversarial review.

### B1. Absence is not evidence — deletion guards

An empty or truncated listing must never be read as "everything was deleted".

*Prevents:* the single worst failure mode in this class of system. *Evidence,
all real:* our own code did this — 50 documents became 50 tombstones in one
pass. Onyx #1161 deleted 976 documents on a network blip. FSCrawler feeds a
swallowed listing failure straight into a deletion decision. AWS ships a
safeguard that skips deletes entirely. Elastic's SharePoint GUID collisions
caused *"silent overwrites, 52% data loss with zero error reporting"* (#4222).

*The generalisation from six sync engines:* the systems in production longest
have the most guards, and they are all one rule. rclone — any error disarms
deletion, plus `--max-delete`. bisync — empty-listing abort, excess-ratio abort,
all-changed abort, and `--check-access` sentinel files proving the tree is the
right tree. Syncthing — a `.stfolder` marker must exist, and per-file absence is
confirmed by a dedicated probe. Norconex — orphan handling only runs if the
session *completed*; an aborted run resumes rather than re-baselines, and the
default is re-verify, not delete.

*Status:* built (`DeletionGuard`).

### B2. Declared enumeration completeness

The connector states whether a listing is complete; the engine does not guess.

*Prevents:* set-difference deletion running against a partial listing.
*Evidence — four independent arrivals*, which is the strongest signal in the
research: ManifoldCF's `MODEL_ALL`…`MODEL_PARTIAL`, CMIS's `capabilityChanges`
enum, `precheck()` in both `unstructured` and Airbyte, and Nango's
`track_deletes`. When four unrelated systems invent the same primitive, it is
not optional.

*Status:* built (`Enumeration`).

### B3. Resync as routine, not incident

A provider invalidating your cursor is normal operation with a defined path
back, not an error to page someone about.

*Prevents:* a dead cursor becoming either an outage or a silent stall.
*Evidence:* Graph returns `410 Gone` with a `Location` header starting a fresh
enumeration; Dropbox returns `reset` on `list_folder/continue`. Neither is
avoidable. **A full re-crawl is therefore a permanent part of the design**, and
`is_full_snapshot` is load-bearing rather than a convenience.

*Status:* built; both providers' resync paths are the same code path as first
crawl.

### B4. Permission fidelity

Take at least as seriously as identity.

*Prevents:* the failure that actually leaks a confidential corpus. *Evidence:*
Box publishes the argument against the whole pattern — copying content into an
external index means *"Permission checks are managed by the third party in
their environment and can be out of sync with Box."* Microsoft: incremental
crawls handle **neither deletions nor permission changes**. Google: ACLs on a
separate 30-minute-to-**7-day** schedule. AWS admits a security regression on
migration: *"you lose the per-user and per-group access distinctions."*

> Permission drift, not identity drift, is what leaks an investor corpus.

*Status:* **not built.** `permissions` is a declared capability and nothing
consumes it. The single largest gap in the system.

## Tier C — economics

Not differentiators. They decide whether the thing is affordable to run and to
maintain.

| Feature | Prevents | Evidence | Status |
|---|---|---|---|
| **Cheap check before expensive check** — ETag/rev before hashing, hash before reprocessing | re-downloading an unchanged corpus every pass | Spacedrive splits cheap identity hash from expensive verification hash | built; a WebDAV rescan costs zero downloads |
| **Chunk-granular invalidation** | a one-byte edit re-embedding a 200-page document | Khoj re-embeds only changed chunks; Dify caches per chunk. Document-level invalidation makes us **worse than both** | **open** |
| **Refcounted artifacts** | GC that either leaks or deletes live data | Spacedrive `entry_count`; PipesHub's five-part refcount with skip-on-exception; Nuxeo's blob store | **open** — required *before* any GC |
| **Additive, removable markings** | "re-embed with a new model" being a migration | CMIS §2.1.9 secondary object types. Cautionary tale: Context Chat — *"you cannot change the embedding model after installing the app"* | **open** |
| **Declarative auth** | the "connectors are cheap" claim dying on OAuth | Nango: 27,392 lines of `providers.yaml` as data, then ~50-line connectors | **open** |
| **Queue out of the main RDBMS** | the operational wall every mature system hits | ManifoldCF: `VACUUM FULL` and 76-second query plans. Context Chat's `action_queue` reached **42 GB / 116M rows** and 87% disk | planned (Redis) |

## Tier D — the operational surface

Undervalued, and the research is unambiguous about why it matters: it is where
you find your own bugs.

**A read-only inspector.** Building it surfaced a real defect within minutes —
`UNCHANGED` events were being persisted, one per untouched document per pass,
which at 25k documents on a five-minute interval is ~7M rows/day of noise
burying everything that matters.

**Colour that encodes cost, not category.** Amber for bookkeeping, indigo for
reprocessing, rose for tombstones. The table then *teaches* the central
distinction instead of listing rows.

**State the consequence, never the score.** A "Tier 2" badge reads as a quality
ranking of the connector when it is a fact about the provider's API, and it
hides *which* capabilities are missing. Nextcloud is the case that proves it:
durable file ids but no change feed and no listing hashes — so "tier 2" says
nothing, while *"identity is exact, change detection costs a read"* is
immediately actionable.

---

# Part 2 — Reusable learnings

The transferable part. Each is stated as a rule, with the system that taught it.

### L1. Absence is not evidence

Never let a failed, partial, or empty read become a destructive decision.
Require positive proof of the tree (`--check-access`, `.stfolder`), require the
session to have *completed* before acting on differences, and cap the blast
radius (`--max-delete`, ratio aborts). **Corollary:** the youngest systems have
the fewest guards and exactly the corresponding bugs.

### L2. Identity by interception is not identity by observation

Every system with durable identity is the repository that mints the ids — it
sees the rename because it *performed* it. That guarantee is total inside its
write path and **zero** outside it: Nextcloud's `fileid` survives a cross-storage
move it performed and dies on a rename done on the SMB share behind its back.

If you never own the write path, every reconstruction technique — content
hashing, size pre-filtering, pairing heuristics, tombstone discipline — is
load-bearing rather than optional. Know which of the two you are building.

### L3. Put the name and the identifier in different objects

Perkeep and git-annex have **no rename-detection code at all** — not because
they solved a hard problem but because they never created it. Store a path as
identity and you must detect renames forever; store it as an attribute of an
identity and folder renames become O(1) instead of O(n).

### L4. Container-scoped ids are not global ids

Stable ids are scoped on *every* provider: SharePoint per drive, Dropbox per
namespace, OpenCloud per space. A move across that boundary arrives as an
unrelated delete plus create **with no correlation key** — indistinguishable
from data loss followed by new data. Content-hash pairing is the only recovery,
so it must run for tier-1 providers too. Gating it on "no stable ids" was a real
bug in our code.

### L5. Namespace anything that looks like a hash

Dropbox's `content_hash` is a 4 MiB block tree; ours was flat SHA-256. Same
bytes, two primary keys, **cross-provider dedup silently fails** — and our own
tier-1 test double used flat SHA-256, so the test passed while reality would
not. Prefix the algorithm (`sha256:…`) from day one. *Corollary:* a test double
that is more convenient than the real provider will hide the bug you built it to
catch.

### L6. A cache key must name every input

Ours is `content_hash + processor + processor_version + config_hash` — and it
omits the *upstream artifact* the processor consumed. Bump the extractor and the
summariser happily serves a summary computed from text that no longer exists.
Still open in our code. If an output depends on an input, the key says so.

### L7. Cheap signal, then expensive signal

Provider version marker → size → hash → bytes. Each step only if the previous
one is inconclusive. Spacedrive formalises this as two different hashes with two
different jobs. Without it, an idle scan costs a full corpus download.

### L8. Declare capabilities; never branch on provider

Absorb provider asymmetry at exactly one place, driven by a declared capability
set, so no `if source == "dropbox"` exists anywhere else. **And keep capability
axes honest about what they mean** — we conflated "has a durable id" with "can be
addressed by that id", and WebDAV separates them: it issues `oc:fileid` and then
refuses it as a locator. That conflation would have 404'd every download.

### L9. Enforce architecture with tests, not documents

A layering rule that lives only in prose rots. Ours is a test, and it has now
caught three real violations — two of my own incomplete edits and one new module
from a concurrent session that had no declared place in the architecture. A
document describes intent; a test describes reality.

### L10. Build the unglamorous layer first

Demos sell vector search. Nobody demos "I renamed a file and the summary
survived." That asymmetry is precisely why the gap exists — and why the projects
that built the flashy layer first hit the identity wall later, when retrofitting
is painful. Ship the substrate before the connectors and processors that five
other projects already do better.

### L11. Adversarial research pays for itself before it concludes

Eleven deep dives commissioned to *disprove* the project's premise retired three
of four differentiators — and found **six defects in our own code**, two of them
severe enough to have destroyed a corpus. Commission the case *against* your
design and reproduce it without softening.

### L12. Distinguish "cheap" from "legible"

*"A rename costs nothing"* is two separate claims. Content addressing makes it
**cheap**; only durable identity makes it **legible**. Systems that conflate
these ship the first and claim the second.

### L13. Know which arguments are about the market and which about the machine

The strongest case against building this had six arguments. Four were market
arguments — competitors, pricing, category economics, base rates of death — and
they bite only if you intend to sell it. Two were engineering arguments and bite
either way: *nobody pays for durable identity* and *the differentiator may be an
engineering value rather than a customer value*. Sort them before deciding, or
you will answer the wrong ones.

---

# Part 3 — Provider trap catalogue

Indexed for the next connector. Full detail in
[`archive/research/dropbox.md`](archive/research/dropbox.md) and
[`archive/research/sharepoint.md`](archive/research/sharepoint.md).

## Dropbox

| Trap | Consequence |
|---|---|
| `DeletedMetadata` has **no id and no file-vs-folder tag** | tombstones are path-keyed while observations are id-keyed; you must keep your own `path → (id, kind)` index and cascade folder deletions yourself |
| A move is delete + add with **no ordering guarantee** | drain every page before resolving, or a move straddles a batch and emits a phantom delete |
| A folder rename emits **no descendant entries** | every document underneath silently orphans unless you expand the subtree |
| **Case-only renames emit nothing at all** | `path_display` drifts permanently |
| Cursor encodes the original `ListFolderArg` | changing `recursive`/`include_deleted` later = full re-crawl for every account |
| Paper and Google Docs have **no `content_hash`** | `hash_without_download` is a floor, not a promise; fall back to `rev` |
| SDK default `max_retries_on_rate_limit=None` | retries **forever**, sleeping in the calling thread — a daemon wedges silently |
| Team space needs `Dropbox-API-Path-Root` | without it you silently see only the member folder |

## SharePoint / Graph

| Trap | Consequence |
|---|---|
| `driveItem.id` is unique only **within a drive** | identity is `(driveId, itemId)`; a cross-library move mints a new id with no correlation key |
| Delta **never returns a path** | you must materialise the tree locally — mandatory work, not an optimisation |
| Delta omits `cTag` on ODB/SPO | the documented cTag re-download check **cannot be followed from the feed** |
| Only `quickXorHash` is populated | `sha256Hash` is documented as *"isn't supported. Don't use."* |
| Permissions cost **5 resource units** each | ~500 calls/min on a 5k-seat tenant; 10M items ≈ 14 days |
| Faithful permission-change tracking needs `Sites.FullControl.All` | a *read-only* connector requesting full control — a security conversation, not a technical one |
| Notifications carry no item identity, max latency **6 hours** | a doorbell, not a diff; a periodic safety-net delta is required |
| Endpoint marked "drop" if >15% of responses exceed 10s | notifications discarded, unrecoverable — validate, enqueue, return |

## WebDAV / Nextcloud

| Trap | Consequence |
|---|---|
| `oc:fileid` is durable but **not addressable** | WebDAV locates by path only; preferring the id 404s every download |
| `Depth: infinity` is refused or throttled | traverse `Depth: 1` per collection |
| `oc:checksums` is SHA1/MD5/ADLER32 | never use as `content_hash` — mixing algorithms in one content-address space breaks dedup silently |
| `oc:permissions` is the **caller's own rights** | not an ACL; do not declare `permissions=True` on the strength of it |
| Generic servers have no fileid at all | a flavour that promises ids and gets none must fail loudly, or every scan reads every file as new forever |

---

# Part 4 — What not to build

The research's clearest instruction, and the cheapest advice in it.

| Don't build | Adopt | Caveat |
|---|---|---|
| Processing + retrieval (Layers 3–4) | **Haystack** (Apache-2.0) — `self.id = self.id or self._create_id()`, so `Document.id` is assignable and we pass our own identity | its own derivation hashes content **plus meta**, and `converters/utils.py:54` puts `file_path` in meta |
| Element extraction | `unstructured` | salts element ids with the filename — `unique_element_ids=False` plus a normalised `metadata.filename` are mandatory |
| OAuth plumbing | Nango-style declarative provider config | |
| A vector database | Postgres + pgvector until measurement says otherwise | |

**Warnings worth repeating.** Don't let connectors own their UI — that is why
ManifoldCF's connector set froze in 2018. Don't let a connector define its own
change signal — Cognita's loaders converged on `str(os.lstat(path))`. And
connectors are a treadmill: ManifoldCF's Dropbox connector still imports the API
v1 SDK, retired in 2017. ~300 engineer-hours per connector per year is the
industry figure, and **91% of Airbyte's 598 sources are not maintained by
Airbyte**.

---

# Part 5 — Open defects in our own code

From the research, current as of this document. The investigation paid for
itself here regardless of any build decision.

| # | Defect | Status |
|---|---|---|
| 1 | Empty listing tombstoned the whole corpus | **fixed** — `DeletionGuard` |
| 2 | Hash pairing gated on tier 3, so cross-container moves slipped through | **fixed** — pairing always runs |
| 4 | `content_hash` had no algorithm namespace | **fixed** — `namespaced_hash` |
| — | Enumeration completeness undeclared | **fixed** — `Enumeration` |
| 3 | Cache key omits the upstream artifact it consumed (L6) | **open** |
| 5 | Version conflates blob with assembly — no rollback, no multi-file documents (Mayan's `DocumentFile`/`DocumentVersion` split) | **open** |
| 6 | No home for human-asserted metadata; a corrected summary is overwritten by the next sync | **open** |
| 7 | Chunk-granular invalidation absent — a one-byte edit reprocesses everything | **open** |
| 8 | **Permission fidelity entirely absent** (B4) | **open — largest gap** |

---

## The one-paragraph version

Build the substrate, not the search. Identity independent of path, history as a
queryable surface, and derived work keyed by content are the three things nobody
has, and only the second is immune to falling inference prices. Correctness
between crawls is the second-order differentiator, and it reduces to one rule:
absence is not evidence. Everything above the substrate — extraction, embedding,
retrieval, chat — should be adopted rather than written. And take permissions at
least as seriously as identity, because permission drift is what actually leaks
a corpus.
