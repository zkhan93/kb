# Competitive landscape: is this already solved?

Eleven parallel deep dives, one shared evidence rubric, ~14,000 lines of
findings in [`competitors/`](competitors/). Every agent was told to be
adversarial — *we want to discover the project is redundant* — and to cite
source code, specs, and issue numbers rather than marketing.

**Verdict up front: not redundant, but the claim is much narrower than we
started with. Three of our four original differentiators were retired by
evidence. What survives is one specific, unoccupied join.**

---

## 1. The rubric

Every product was put through five falsifiable tests, chosen because they are
cheap to check in source and expensive to fake:

| Test | What it asks |
|---|---|
| **Rename** | file renamed at source → same identity? derived work retained? |
| **Move** | same, across folders |
| **Folder rename** | a folder of 1,000 files renamed → what happens to descendants? |
| **Delete → restore** | deleted then re-added → same identity? history intact? |
| **Duplicate** | identical bytes at two paths, or in two providers → processing reused? |

Plus: is there a persisted cursor, location history, version history, and are
tombstones real or is deletion destructive?

---

## 2. The matrix

✓ pass · ~ partial · ✗ fail · — not applicable

| | Rename | Move | Folder | Del→Restore | Dup | Cursor | Loc. history | Ver. history |
|---|---|---|---|---|---|---|---|---|
| **RAGFlow** | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | ✗ | ✗ |
| **PipesHub** | ✓ | ✓ | ~ | ✗ | ✓ | ✓ | ✗ | ✗ |
| **ingestlib** | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ | ✗ | ✗ |
| **Spacedrive** | ✓ | ✓ | ✓ | ~ | ✓ | — | ✗ | ✗ |
| Onyx | ✗ | ~ | ✓ | ✗ | ✗ | ~ | ✗ | ✗ |
| ManifoldCF | ✗ | ✗ | ✗ | ✗ | ✗ | ✓ | ✗ | ✗ |
| LlamaIndex | ✗ | ✗ | ✗ | ✗ | ~ | ✗ | ✗ | ✗ |
| unstructured-ingest | ~ | ~ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| Airbyte (files) | ✗ | ✗ | ✗ | ✗ | ✗ | ✓ | ✗ | ~ |
| Nango | ✓ | — | — | **✓** | ✗ | ✓ | ✗ | ✗ |
| Open WebUI | ✗ | ✗ | ✗ | ✗ | ✗ | ~ | ✗ | ✗ |
| AnythingLLM | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| Dify | ✗ | ✗ | ✗ | ✗ | ~ | ~ | ✗ | ✗ |
| Paperless-ngx | — | — | — | ~ | ~ | ✗ | ✗ | ~ |
| Docspell | — | — | — | ~ | ~ | ✗ | ✗ | ✓ |
| Alfresco / CMIS | ✓* | ✓* | ✓* | ✓* | ✗ | ~ | ✗ | ✓ |
| Nextcloud + ContextChat | ✓* | ✓* | ✓* | ✗ | ✗ | ✗ | ✗ | ✗ |
| rclone | ~ | ~ | ✗ | — | — | ✗ | ✗ | — |
| Perkeep | ✓ | ✓ | ✓ | ✓ | ✓ | — | ✓ | ✓ |
| restic / borg | — | — | — | — | ✓ | — | ✗ | ✓ |

`*` = only for content it owns the write path to. See §4.

**Zero of twenty** have both an external-provider cursor *and* tombstones with
history. That is the entire finding.

---

## 3. What we retired

Intellectual honesty first: three claims did not survive.

**"Renames destroy derived work."** False of RAGFlow, PipesHub and ingestlib.
RAGFlow uses `Hash128(kb_id : connector_id : source_id)` off the provider's
object id, with connectors *forbidden* to mint ids. PipesHub has a
`virtual_record_id` keying all derived work, and a comment naming the bug they
fixed: *"Resetting unconditionally made every full re-sync re-embed the entire
already-indexed set."* Renames cost them nothing.

**"Content-addressed identity is novel."** `ingestlib` makes `doc_id` *be* the
sha256 of content, with an explicit `"moved"` status and a code comment reading
`# THE MOVE CASE`. 13.9k LOC, 98 test files. Spacedrive's v2 schema is our
Layers 2–3 almost line for line.

**"We deliver cross-provider dedup."** Not as implemented — see §5.

---

## 4. What survives, and why the gap is structural

The sharpest framing came from the ecosystem sweep:

> **Every system with durable identity is the repository that mints the ids.**

CMIS, JCR, Alfresco, Nextcloud, Perkeep, Spacedrive, restic — all own the
storage. They see the rename because they *performed* it. That is **identity by
interception**.

Nextcloud proves the distinction better than any argument. Rename through
Nextcloud and `oc:fileid` survives, embeddings intact, asserted by the server's
own `UpdaterTest`. Rename on the underlying storage and the admin manual says:

> "the scanner cannot reliably detect that an entry was renamed. It sees the old
> name as deleted and the new name as a newly created entry. This causes
> metadata loss: all shares, tags, comments, and activity history associated
> with the old entry are permanently deleted… If users rename files or folders
> directly on the external storage (outside Nextcloud), that metadata loss is
> **unavoidable**."

Our position is **identity by observation**: no write path, no interception,
reconstructed from a change feed alone. Nobody occupies it, and the reason is
structural rather than accidental.

The economics explain the rest. Alfresco's staleness check is *named*
`cm:contentHashCode` and hashes `contentUrl + mimetype` — where contentUrl is
`store://…/GUID.bin`. Byte-identical content therefore gets two rendition sets
and two transform runs. Nuxeo content-addressed its *binary store* (bytes were
expensive) but not its *conversions* (compute was cheap). CMIS §2.1.4.2
specifies renditions as *"specific to the version of the document"* — the
standard **cannot express** content-addressed derived work.

> The only question worth asking used to be *"is this stale?"*, never
> *"has anyone already computed this?"* LLM extraction inverted that. The value
> of content-addressed derived work is a 2023+ phenomenon.

And federation was never meant to last: Simflofy's job types are *"Simple
Migration"* and *"Incremental Migration"*, and in-place federation is configured
by **unchecking "Include Binary" on a migration job.** Federation is a migration
with the copy step disabled. All of them are read-write, which is what makes a
5-minute poll rational — so **our read-only constraint is not a limitation, it
is the simplification that makes correct reconciliation affordable.**

### One correction: the self-hosted quadrant is not empty

**Atolio** occupies it, and the documentation is unambiguous — *"Deployment
guides for Atolio on Kubernetes you operate yourself, on-premise or air-gapped"*,
and the strongest data-handling quote in the survey: *"No indexed content or
query data leaves your infrastructure boundary to reach Atolio-operated
systems."* Models are the customer's, including self-hosted Llama. ~42 shipping
connectors. Sync is claimed as *"rolling… without full re-crawls"*, corroborated
by their Google scopes (`drive.activity.readonly`).

So VISION.md's claim that this quadrant is empty was wrong. What is true:

- **Identity and history: nothing published at all.** No document-id contract,
  no rename/move semantics, no version or prior-location surface anywhere on
  their site or docs, no patents located. Unknown, not proven absent.
- **$10,000/month on AWS Marketplace** — a ~$120k/yr floor, plus a real
  professional-services attach. Not a self-hosting option for a team.
- ~21 employees, $24M total, Series A Sep 2025. Alive and accelerating (USAF
  SBIR Phase II, Carahsoft public-sector distribution).

Their wedge is precisely ours — the deployment boundary — which is validation
that the boundary matters commercially, and a warning that we are not alone in
seeing it.

### Market signal: the hyperscalers are retreating from this category

- **Amazon Kendra** is in *"Maintenance Mode, effective June 30, 2026"* and
  *"as of July 30, 2026, the service is no longer open to new customers."* AWS
  publishes the migration cliff itself: **"Kendra: 32+ connectors | Bedrock
  Managed KB: 7 connectors."**
- **Amazon Q Business** — *"no longer open to new customers"*, with an
  AWS-admitted security regression on migration: *"you lose the per-user and
  per-group access distinctions that Q Business enforced at the index level."*
- **Google Cloud Search**: no formal EOL, but a redirect chain into Gemini
  Enterprise — operational, unmarketed.
- **Microsoft** renamed twice and retired nothing.

Elastic Workplace Search was discontinued; AWS has now effectively exited
twice over. **Connector-maintenance economics are visibly defeating large
vendors**, which cuts both ways: it is why the gap persists, and it is the main
risk to us attempting breadth.

### The surviving claim, stated precisely

> External-provider sync with real cursors, joined to content-addressed derived
> work, with tombstones and location/version history — for sources we do not own
> the write path to.

`bizon` has the best cursor and no documents. `ingestlib` has the best identity
and no cursor. **Nobody has both.**

---

## 5. Six defects the research found in *our* code

The investigation paid for itself here regardless of the build decision.

| # | Defect | Status |
|---|---|---|
| 1 | **Empty listing tombstoned the whole corpus.** 50 docs → 50 tombstones in one pass. Same class as Onyx #1161 (976 deleted on a network blip) and FSCrawler feeding a swallowed listing failure into a deletion decision. | **fixed** — `DeletionGuard`, 3 tests |
| 2 | **Hash pairing gated on tier 3.** Stable ids are container-scoped on *every* provider — SharePoint per drive, Dropbox per namespace, OpenCloud per space — so cross-container moves slipped through as delete+create. | **fixed** — pairing always runs |
| 3 | **Cache key had no upstream reference.** Bump the extractor and the summariser silently serves a summary computed from the old text. | open |
| 4 | **`content_hash` has no algorithm namespace.** Dropbox's hash is a 4 MiB block-tree; ours is flat sha256. Same bytes → two primary keys → **cross-provider dedup silently fails**, and our tier-1 test double uses flat sha256 so the test *passes* while reality would not. | open |
| 5 | **Version conflates blob with assembly.** Mayan's `DocumentFile` / `DocumentVersion` split allows rollback and multi-file documents; ours cannot express either. | open |
| 6 | **No home for human-asserted metadata.** First corrected summary is overwritten by the next sync. Spacedrive scopes `UserMetadata` to *entry or content identity* — the right shape. | open |

---

## 6. The steal list

Ranked by value. Every item is from a system that shipped it.

1. **Cursor as a typed row, not a string.** `Token(opaque) | Timestamp(t) | RequiresFullRescan` (CMIS `changeLogToken` + its `changesIncomplete` flag), persisted with a status machine and attempt counters (`bizon`). Graph `410` and Dropbox `reset` make resync **routine, not an incident.**
2. **Declared enumeration completeness.** Four independent arrivals: ManifoldCF's `MODEL_ALL`…`MODEL_PARTIAL`, CMIS's `capabilityChanges` enum, `precheck()` in both unstructured and Airbyte, and Nango's `track_deletes`. This is what makes set-difference deletion *safe*. Not optional.
3. **Generation-based deletion sweep.** Checkpoint the observed id set, soft-delete the difference (Nango's anti-join; DataHub's stateful ingestion; ManifoldCF's purgatory states). Three independent arrivals.
4. **Cheap hash / expensive hash split** (Spacedrive) — one for identity, one for verification.
5. **Refcounted artifacts** (Spacedrive `entry_count`, PipesHub's five-part refcount with skip-on-exception, Nuxeo's blob store). Needed before any GC.
6. **CMIS version series** — immutable series id, N immutable members, "latest" derived. Reject PWC and major/minor; the spec itself admits the latter has no defined semantics.
7. **Secondary object types** (CMIS §2.1.9) — additive, removable, independently versionable markings. Makes "re-embed with a new model" bounded instead of a migration. Context Chat's *"you cannot change the embedding model after installing the app"* is the cautionary tale.
8. **Three-state deletion** — `live` / `tombstoned` / `purged`, retention orthogonal.
9. **Chunk-granular hashing.** Khoj re-embeds only changed chunks; Dify caches per chunk. Document-level invalidation makes us **worse** than both on a one-byte edit.
10. **Declarative auth** (Nango's `providers.yaml`: 27,392 lines of OAuth-as-data, then ~50-line connectors). Our "connectors are cheap" claim will not survive OAuth otherwise.

**Warnings.** Don't let connectors own their UI — that is why ManifoldCF's
connector set froze in 2018. Don't let a connector define its own change signal —
Cognita's loaders converged on `str(os.lstat(path))`. Don't put a high-churn
queue in the main RDBMS without a plan — ManifoldCF's wall is `VACUUM FULL` and
76-second query plans; Context Chat's `action_queue` reached **42 GB / 116M rows**
and 87% disk. And *"a rename costs nothing"* is two claims: content addressing
makes it **cheap**, only durable identity makes it **legible**.

---

## 7. Build / don't build

**Don't build** Layers 3–4. Adopt **Haystack** for processing and retrieval —
Apache-2.0, and decisively `self.id = self.id or self._create_id()` means
`Document.id` is assignable, so we pass our own identity. Two landmines to
disarm: Haystack's own derivation hashes content **plus meta** and
`converters/utils.py:54` puts `file_path` in meta; and `unstructured` salts
element IDs with the filename, so `unique_element_ids=False` plus a normalised
`metadata.filename` are mandatory.

**Do build** the identity substrate — and the research says ship it *first*:

> Our advantage is a design decision, not a moat — defensible only if we ship the
> identity engine, content-addressed artifact store, and location history before
> spending effort on connectors and processors that five other projects already
> do better.

### Honest risks

- **RAGFlow is close.** 89k stars, Apache-2.0, 27 Go connectors, renames free.
  "Why not contribute tombstones and content-keying to RAGFlow?" is now a
  serious question, not a rhetorical one. Their own issues (#18116, #14628) show
  users asking for exactly what we'd add.
- **Storage vendors are absorbing this.** A core OpenCloud maintainer has a
  +5,302-line draft PR adding CLIP embeddings, dated five days ago.
- **The framing has a graveyard.** `neumai` got the *interface* right, keyed it
  on paths, and died — 867 stars didn't save "sync sources into a vector DB."
  Quivr **built this exact module, hit our predicted failure modes in production
  (#3302 no tombstone, #3188 duplicates), and deleted it.**
- **Connectors are a treadmill.** ManifoldCF's Dropbox connector still imports
  the API v1 SDK, retired in 2017. That is what unmaintained looks like.

---

## 8. The case against building, at full strength

Commissioned deliberately. Reproduced without softening, because it is the best
analysis in the set.

**1. You are in Atolio's quadrant, ~5 years and $24M late — and Atolio is 21
people.** If sovereignty were as commercially powerful as the thesis assumes,
Atolio would be bigger than it is.

**2. Durable identity is empty because nobody pays for it.** Twelve vendors,
~$1B of capital, a decade of PM attention — and not even **Dropbox**, which owns
`file_id`, `content_hash` and cursors end to end, bothered: those terms plus
"rename" and "version history" appear **zero times** across the Dash security
whitepaper and Dropbox's own engineering post. The parsimonious explanation is
that re-indexing a renamed file is cheap enough that nobody funds a fix. Glean
full-crawls every 6h–28d and has **$300M ARR**. And the value of *not*
recomputing derived work shrinks as inference prices fall roughly an order of
magnitude a year:

> **The moat is draining while you dig it.**

**3. You would be joining the treadmill the incumbents are leaving.** Our own
best evidence cuts both ways — 300 engineer-hours per connector per year
(Merge, ~$50k/integration/yr), **91% of Airbyte's 598 sources not maintained by
Airbyte**, Elastic's SharePoint GUID collisions causing *"silent overwrites, 52%
data loss with zero error reporting"* (#4222), AWS publishing its own retreat as
**"Kendra: 32+ connectors | Bedrock Managed KB: 7"**. A capability model
relocates that pain; it does not remove it. And the industry already found the
exit: **MCP**. All three hyperscalers now accept vendor-maintained MCP servers,
and Microsoft's guidance is literally *"Don't index external data into Microsoft
365."* If MCP wins, "we have connectors" is worth nothing in three years.

**4. The category is being given away.** Free indexing with an M365 licence.
Bundled into every Atlassian seat via Rovo. $21/seat at Google. Dropbox is
dissolving Dash into the base product — never having disclosed a dollar of Dash
revenue across five quarters — *"not a standalone product for a subset of
them."* The market's verdict on standalone cross-source search: customers will
use it and will not pay separately for it.

**5. The base rate is death or absorption.** CloudSearch, Delve, Workplace
Search, App Search, Kendra, Q Business, Search Applications, Carbon (bought and
killed by Perplexity at 4 employees), Graphlit (wound down July 2026 — *"What I
couldn't do was turn that into a profitable, scalable business"*). Six
workplace-search acquisitions in 24 months, **every acquirer a suite vendor**.

**6. The differentiator may be an engineering value, not a customer value.** No
buyer in the survey has published a requirement for identity continuity; no
vendor markets against it. Buyers pay for **permission fidelity, connector
breadth, answer quality**. And Box publishes the argument against the whole
pattern: copying content into an external index means *"Permission checks are
managed by the third party in their environment and can be out of sync with
Box."*

> **Permission drift, not identity drift, is what leaks a confidential investor
> corpus.**

*In one sentence:* a 21-person company already sells the self-hosted air-gapped
local-model version; the platforms give the SaaS version away free; the one thing
nobody built is the one thing no customer has asked to buy; and the cost of the
problem it solves is falling faster than you can build the thing that avoids it.

### What survives the attack

Three things, none of which is a search feature — all three are properties of a
durable registry:

1. **History and lineage as a queryable surface.** Verified absent from every
   product by *schema enumeration*, not keyword search. Microsoft's
   `externalItem` has four properties. Every "version" match in Google's
   Discovery Engine discovery doc refers to *model* versions. This value does
   **not** fall with inference prices.
2. **Correctness between crawls**, where the incumbents publish their own
   failures: Microsoft — incremental crawls handle *neither deletions nor
   permission changes*; Google — ACLs on a separate 30-minute-to-**7-day**
   schedule; AWS — deletes skipped by a safeguard; Elastic — silent 52% loss.
3. **No-egress with local models well below $120k/yr.**

### And the thesis correction that matters most

*"Commercial SaaS is not self-hosted"* is **false**. Atolio, Elastic (unbundled),
Vectara ($500k/yr) and Onyx all occupy self-hosted + source-agnostic +
enrichment. What is genuinely empty is the **durable-identity axis — empty for
everyone, self-hosted or not.**

> The defensible positioning is **self-hosted + durable identity + history as a
> first-class surface** — not *self-hosted + source-agnostic*.

### Which arguments actually apply to us

Arguments 1, 3, 4 and 5 are **market** arguments — they bite only if this is a
product to sell. Arguments 2 and 6 are **engineering** arguments and bite either
way. For an internal system over our own corpus, four of six evaporate; the two
that remain say: drop the cost-saving framing, and take permission fidelity at
least as seriously as identity.
