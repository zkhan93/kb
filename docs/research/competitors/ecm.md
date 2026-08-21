# Prior art: Enterprise ECM & content federation

Adversarial review of Alfresco, Nuxeo, M-Files, OpenText and the CMIS standard, against our
thesis: *a self-hosted, source-agnostic layer maintaining durable file identity across read-only
external storage, where rename/move never destroys derived AI work, deletes are tombstones, and
identical content is processed once.*

Method: primary sources only (OASIS spec text pulled and grepped locally, vendor docs fetched).
Where docs are silent, this document says "docs do not state" rather than guessing.

---

## 0. The CMIS standard — what it actually guarantees

Source: OASIS **CMIS 1.1** (approved 2013), fetched in full from
<http://docs.oasis-open.org/cmis/CMIS/v1.1/CMIS-v1.1.html> and grepped locally.

### 0.1 objectId: immutable, but weaker than it sounds

§2.1.2:

> "Every CMIS object has an opaque and immutable object id, which is assigned by the repository
> when the object is created. An id uniquely identifies an object within a repository regardless
> of the type of the object. Repositories **SHOULD** assign ids that are 'permanent' – that is,
> they remain unchanged during the lifespan of the identified objects, and they are never reused
> or reassigned after the objects are deleted from the repository."

Three things to notice, and they matter:

1. **`SHOULD`, not `MUST`.** Permanence of ids is a recommendation. A conformant CMIS repository
   may reassign or churn ids.
2. **objectId identifies a *version*, not a *document*.** §2.1.13: "Each version of a document
   object is itself a document object, i.e. has its own object id". The document-level identity
   is `cmis:versionSeriesId`, not `cmis:objectId`.
3. **Renaming can legally change the objectId.** A rename in CMIS is `updateProperties` on
   `cmis:name`. §2.2.4.13 (`updateProperties`), Notes:

   > "A repository **MAY** automatically create new document versions as part of an update
   > properties operation. Therefore, the objectId output **NEED NOT** be identical to the
   > objectId input."

   Same note repeated for `bulkUpdateProperties` (§2.2.4.14), whose output is a triple of
   *(original object id, new object id if the update triggered a new version, new change token)*.
   `setContentStream` and `deleteContentStream` also return a new object id in the domain model
   (the AtomPub binding §3.1.9 confesses it cannot carry it: "setContentStream: This does not
   return the new object id and change token as specified by the domain model. This is not
   possible without introducing a new HTTP header.").

**Verdict on B1:** CMIS `objectId` is stable across *move* (move is `moveObject`, which changes
parentage, not identity), is explicitly *not* stable across versioning, and is *not guaranteed*
stable across rename. The only identifier the spec positions as document-level durable identity
is `cmis:versionSeriesId`: §2.1.13.1 — "Each version series has a unique, system-assigned, and
**immutable** version series id." That is the concept worth stealing, not `objectId`.

### 0.2 Paths are derived, never authoritative

§2.1.5.3: paths are *computed* by walking `cmis:path` of the parent and appending a
`pathSegment`; "It is repository specific how a repository chooses the value for pathSegment.
Repositories might choose to use cmis:name or content stream filename for pathSegment token."
So CMIS already treats path as a projection over a graph, exactly as we intend to. CMIS has no
concept of *path history* — no spec text records where an object used to live.

### 0.3 changeToken is a mutex, not a cursor

§2.2.1.3 Change Tokens:

> "The CMIS base object-type definitions include an opaque string `cmis:changeToken` property
> that a repository **MAY** use for optimistic locking and/or concurrency checking to ensure
> that user updates do not conflict. If a repository provides a value for the
> `cmis:changeToken` property for an object, then all invocations of the 'update' methods on
> that object … MUST provide the value of the `cmis:changeToken` property as an input parameter,
> and the repository MUST throw an `updateConflictException` if the value specified for the
> change token does NOT match…"

`cmis:changeToken` is **per-object optimistic concurrency control (an ETag)**. It is *not* the
sync cursor. This is a very common confusion and worth being precise about internally.

### 0.4 The change log — the real cursor, and its documented holes

The sync cursor is the separate **change log token** (§2.1.15.2):

> "The primary index into the change log of a repository is the 'change log token'. The change
> log token is an opaque string that uniquely identifies a particular change in the change log."

§2.1.15.3: repositories supporting it "MUST expose the latest change log token … as a property
returned by the `getRepositoryInfo` service. This will enable applications to begin
'subscribing' to the change log for a repository by discovering what change log token they
should use on a going-forward basis."

Change events (§2.1.15.4) carry an objectId and a ChangeType of `created` / `updated` /
`deleted` / `security`. Note what is **absent**: there is no `moved` or `renamed` change type.
A move surfaces at best as `updated`, and the spec only permits, never requires, it:

> "A repository MAY record events such as filing/unfiling/moving of documents as change events
> on the documents, their parent folder(s), or both the documents and the parent folders."

Capability tiers (`capabilityChanges`, §2.1.1.1) are `none` | `objectidsonly` | `properties` |
`all` — so a conformant repository may give you *nothing but a list of ids that changed*, with
no indication of what changed beyond the ChangeType.

And the killer, from `getRepositoryInfo` (§2.2.2.2):

> "`changesIncomplete`: Indicates whether or not the repository's change log can return all
> changes ever made to any object in the repository or only changes made after a particular
> point in time. … If TRUE, then the change log includes all changes made since a particular
> point in time, but not all changes ever made."

So: the standard anticipates a **truncating change log**, and offers no defined recovery
procedure when your token falls off the end. Every real implementation therefore needs a
full-rescan fallback — which is exactly the design pressure we are under, and evidence that
this problem was known and left to implementors in 2013.

### 0.5 Versioning model (D1)

- **Version series** (§2.1.13.1): "a transitively closed collection of all document objects,
  other than any Private Working Copy … Each version series has a unique, system-assigned, and
  immutable version series id." Ordering is conceptual, by `cmis:creationDate`.
- **Latest version** (§2.1.13.2) = most recent `cmis:lastModificationDate`. "When the latest
  version of a version series is deleted, a previous version (if there is one) becomes the
  latest version."
- **Major versions** (§2.1.13.4): "The CMIS specification does **not define any
  semantic/behavioral differences** between major and non-major versions in a version series."
  Major/minor is a *label convention*, nothing more. Do not copy it expecting semantics.
- **PWC** (§2.1.13.5.1): `checkOut` creates a new document object (the Private Working Copy);
  `checkIn` on the PWC creates the new version. PWC updatability is an optional capability
  (`capabilityPWCUpdatable`). This is a pessimistic-locking authoring model — it assumes the ECM
  *owns* the file. It is structurally inapplicable to read-only external sources, and we should
  not import it.
- §2.1.13.3: "Repositories NEED NOT allow the non-latest versions in a version series to be
  updated, queried, or searched." — i.e. even *search over history* is optional.

### 0.6 Renditions are keyed to the node-version, not to content (E1, spec level)

§2.1.4.2:

> "A CMIS repository MAY expose zero or more renditions for a document or folder in addition to
> a document's content stream. CMIS provides **no capability to create or update renditions**
> accessed through the rendition services. **Renditions are specific to the version of the
> document or folder** and may differ between document versions."

So at the spec level, derived content is bound to *(object, version)* — not to a content hash.
Two documents with byte-identical content are two rendition sets. The spec has no notion of
"process identical content once". Rendition attributes include `streamId`, `mimeType`, `kind`
(`cmis:thumbnail` is the one defined kind), and an optional `renditionDocumentId` whose
"[r]eferential integrity … is repository specific."

**This is the single clearest gap in the prior art relative to our thesis:** the standard that
defined ECM interoperability treats derived content as a property of a node version, and
therefore cannot express "content-addressed derived work that survives a rename".

