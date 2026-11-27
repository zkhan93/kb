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


---

## A. The federation question

### A1. In place, or migrate?

**Several of these genuinely do in-place federation.** Being precise:

| System | In-place federation? | Mechanism |
|---|---|---|
| **Alfresco** (core, Community) | No | Content must live in an Alfresco content store. Federation is an *add-on*. |
| **Alfresco Federation Services** | **Yes** — "Manage in Place" | An Alfresco node is created whose `contentUrl` resolves through a proxying content store to the external system. |
| **Nuxeo Live Connect** | **Yes** | A Nuxeo document holds a `ManagedBlob` whose key points at a cloud file; the bytes stay in the cloud. |
| **Nuxeo Federation Framework** | **Yes** | Same Simflofy engine as Alfresco FS, with a Nuxeo-side blob provider. |
| **M-Files IML / External Repository Connectors** | **Yes** — this is the architectural centre of the product | External objects appear as *unmanaged* objects; "their respective file data continues to reside on the source system" even after promotion. |
| **OpenText / Documentum** | Partially, and largely opaque | Archive Center / Extended ECM do storage-tier and "connected workspace" integration. Product docs are behind a customer login, so this document does not assert specifics. |

**Alfresco Federation Services** is an add-on module that "provides a powerful and easy way to search
and manage content federated from leading business systems and content management applications", and
"Manage in place functionality allows you to access, control, and govern content residing in more
than sixty different business and content repository types." The Alfresco-side component is
**Transparent Content Services (TCS)** — "an Alfresco module that enables Manage in Place
capabilities using Simflofy's content services, allowing you to manage multiple repositories through
Alfresco, without having to move the file contents", which "works as a new content store that
leverages Simflofy's REST API to push and pull content."
(<https://docs.alfresco.com/federation-services/latest/>,
<https://connect.hyland.com/t5/alfresco-blog/federated-search-and-content-federation-solutions-for-alfresco/ba-p/119529>)

**Important lineage finding:** Alfresco Federation Services *is* Simflofy, acquired by Alfresco in
2020. The **Nuxeo Federation Framework** is *also* Simflofy — Nuxeo's own docs say federation
"[relies on] Simflofy, which 'queries 3rd party repositories to fetch content based on rules' and
'creates documents in Nuxeo with references to these contents'". And Objective Corporation ships
the same engine as "Objective 3sixty". So the entire "in-place ECM federation" category in 2026 is
substantially **one OEM'd product with three brand names**, now all under Hyland.
(<https://doc.nuxeo.com/nxdoc/nuxeo-federation-framework/>,
<https://helpdocs.objective.com/3sixty4_3/Content/connectors/alfresco.htm>)

Note also: `docs.simflofy.com` **no longer resolves** (NXDOMAIN as of this writing) and
`docs.alfresco.com` 301s into the `docs.hyland.com` JavaScript portal. The primary technical
documentation for this category is actively decaying.

### A2. What can each federate over?

**Alfresco Federation Services / Simflofy / 3sixty** — the connector list from the docs navigation
is the broadest in the industry, and it covers our targets:

- Cloud/EFSS: **Dropbox**, Box, Google Drive, **Microsoft Graph (SharePoint, Teams, OneDrive)**
- Filesystem-ish: **File System**, Bulk File System, FTP, **WebDAV**
- Object storage: Amazon S3, Amazon Glacier, Azure Blob, Centera, MongoDB / GridFS
- Legacy ECM: Documentum, IBM FileNet, OpenText Content Server, Meridio, iManage, DocuShare,
  DocuWare, Nuxeo, Alfresco, Objective ECM/Nexus, Oracle WebCenter Content
- Messaging/SaaS: Exchange, Gmail, Jira, ServiceNow, ZenDesk, Salesforce, Twitter
- Generic: **CMIS**, JDBC, Oracle, CSV, Kafka, Elasticsearch, Solr

So the answer to "has anyone built a connector layer over Dropbox + SharePoint + WebDAV + network
shares" is **yes, and it has 60+ connectors** — but see F1 for the catch (it is not self-hostable
by us on any realistic terms).

**Nuxeo Live Connect** covers Google Drive, Box, Dropbox, OneDrive — the docs' default
implementations are Google Drive and Box, described as "designed to allow many implementations".
(<https://doc.nuxeo.com/nxdoc/nuxeo-live-connect/>)

**M-Files** connectors are catalogued rather than documented: the user guide punts to
"Refer to [M-Files Catalog](https://catalog.m-files.com/product-category/iml-connector) to see the
available connectors." Network folders, SharePoint/SharePoint Online, OneDrive, Google Drive,
Dropbox, Box, Documentum and OpenText connectors exist as separately-sold catalog items, many
built by partners rather than M-Files.
(<https://userguide.m-files.com/user-guide/latest/eng/connectors.html>)

### A3. Read-only or read-write?

All three are architected as **read-write**, and this is the deepest divergence from our thesis.

- **Nuxeo Live Connect** is explicitly read-write: "Update of the document" is in the feature
  matrix for both Google Drive and Box, and it does *native versioning* — "a versioning order is
  sent to the backend so as to make a version of the file on the backend."
- **M-Files** promotion makes external objects "first-class citizen[s]" that "can be edited and
  enriched with metadata in the same fashion as information is commonly processed in M-Files."
- **Alfresco FS / TCS** is a content store that can "push and pull content" — write-through.
- CMIS itself is a full CRUD + checkout/checkin API.

**Nobody in this category treats the external source as authoritative and read-only.** They all
assume they will become the write path. That assumption is what forces them into
migration-flavoured designs and is the root of most of the identity fragility below (§B4).


---

## B. Identity — the important part

### B1. CMIS objectId

Answered in full in §0.1. Summary: opaque and immutable per §2.1.2, but **`SHOULD` not `MUST`**;
identifies a *version*, not a document; `updateProperties` (i.e. rename) "NEED NOT" return the same
objectId. Document-level durable identity in CMIS is `cmis:versionSeriesId`, which *is* specified
as "unique, system-assigned, and immutable" (§2.1.13.1).

Per-vendor:

- **Alfresco** identity is the `nodeRef` (`workspace://SpacesStore/<uuid>`). It is a UUID assigned
  at creation and is stable across rename and move — renaming changes `cm:name`, moving changes the
  primary child association, neither touches the node's id. Alfresco's CMIS objectId is derived
  from the nodeRef.
- **Nuxeo** identity is the document UUID, likewise stable across rename and move; the path
  (`ecm:path`) is a separate, derived attribute.
- **M-Files** identity is "a combination of **object type ID** and **object ID**, both positive
  integers. The combination of these IDs … uniquely identify a specific object within the M-Files
  vault." (<https://developer.m-files.com/Getting-Started/Vault-Structure/InternalAndExternalIDs/>)

So for **native** content, all three have durable identity. The interesting question is federated
content, which is B3/B4.

### B2. M-Files: "what a document IS, not where it lives"

This is real, and it is the strongest prior art for the *identity* half of our thesis.

M-Files has **no folder hierarchy in the storage model at all.** Objects live in a flat vault
identified by `(object type ID, object ID)`; everything a user perceives as a folder is a *view* —
a saved metadata query. So "moving a file" in M-Files is not an operation on the object; it is a
change to a property value, which changes which views the object appears in. There is no path to
break, because there is no path. This is the design our own path-as-projection model converges on,
and M-Files got there in the 2000s.

M-Files also separates *internal ID* from *DisplayID* / *External ID*: "The term `External ID` and
`Display ID` are used interchangeably … this is simply the ID which is shown on the metadata card
instead of the internal ID." For external systems, "Data from external systems uses the source
system's primary key (number, GUID, or other unique value) as the DisplayID."
(<https://developer.m-files.com/Getting-Started/Vault-Structure/InternalAndExternalIDs/>)

**But — and this is the crux — does it survive external-source renames?** For *external repository*
objects, the addressing is a composite of connector + external id + external version id. From the
M-Files Web Service IML reference, an unmanaged object is addressed as:

```
http://myfiles.mycompany.com/REST/objects/0/umyrepository%3A123456/uversion1/properties
```

— i.e. `u` + `<ExternalRepositoryName>` + `:` + `<ExternalRepositoryObjectID>`, then
`u<ExternalRepositoryObjectVersionID>`.
(<https://developer.m-files.com/APIs/REST-API/Reference/iml/>)

So M-Files' external identity is exactly `(connector, external object id, external version id)`.
That is a good shape — **and it is precisely the shape we want.** The catch: `ExternalRepositoryObjectID`
is **supplied by the connector author**. M-Files defines the slot; it does not define, validate, or
reconcile what goes in it. The connector template docs specify only that a session "implements
`IRepositorySession` and `IFolderSource` at a minimum"
(<https://developer.m-files.com/Intelligent-Metadata-Layer/External-Repository-Connectors/Visual-Studio/>);
the developer portal does **not** document any change-enumeration interface, any requirement that
the external ID be path-independent, or any reconciliation behaviour. A connector author who
returns the file path as the object ID gets a system that breaks on every rename, and nothing in
M-Files will stop them or notice.

**Verdict on B2:** M-Files solved "identity independent of location" for *its own* objects
completely, and defined a correct-shaped *slot* for external identity. It did not solve — or even
specify — durable identity *across external renames*. That is delegated to per-connector code.

### B3. Rename / move / delete-restore tests, for FEDERATED content

Applying the three tests to external content. "Docs do not state" is a real answer here and
appears often — which is itself the finding.

| Test | Alfresco FS (MIP) | Nuxeo Live Connect | M-Files ERC |
|---|---|---|---|
| **Internal rename** (rename in the ECM) | Survives — nodeRef unchanged, `contentUrl` unchanged | Survives — UUID unchanged, blob key unchanged | N/A: renaming = changing a property; no path exists |
| **Internal move** | Survives — nodeRef unchanged | Survives | N/A |
| **External rename** (renamed in Dropbox/SharePoint) | **Depends entirely on the connector's `documentId`.** MIP stores `contentUrl` as `connectorId://documentId`. If documentId is an opaque source id (Graph driveItem id, Dropbox `id:`), it survives; if it is a path (File System, FTP, WebDAV connectors), it breaks. Docs do not state per-connector. | Blob key encodes the cloud file id; a Google Drive/Box file id survives rename, so the reference survives. Nuxeo's `cmis:name`/title may go stale until the scheduled sync runs. | Depends on the connector's `ExternalRepositoryObjectID`. Docs do not state any requirement or reconciliation. |
| **External move** | Same as rename | Same as rename | Same as rename |
| **External delete then restore** | Docs do not state. There is no documented tombstone concept; the Alfresco node persists with a `contentUrl` that no longer resolves — a dangling reference, not a tombstone. | Docs do not state. The `ManagedBlob` becomes unresolvable; the Nuxeo document (and its metadata) remains. | Docs do not state. |
| **Derived work preserved across external rename?** | Renditions are children of the Alfresco node, and the node survives → **yes, if the reference survives.** | Thumbnails/conversions attach to the document → **yes, if the blob key survives.** | Docs do not state. |

The one genuinely positive finding: because all three anchor derived work to *their own* durable
node id rather than to a path, an external rename that the connector resolves correctly **does not**
destroy derived work. So the "rename destroys derived work" failure mode is not inherent to ECM
architecture — it is a property of naive path-keyed syncers. What none of them provide is a
*guarantee*, a *reconciliation mechanism*, or a *tombstone*.

### B4. The crux: what happens when the external system renames behind its back?

This is where the prior art is thinnest, and the honest answer per system:

**Nuxeo Live Connect** — the only one with an explicitly documented answer, and it is *polling, not
reconciliation*: "cloud files can be changed externally [so] Nuxeo Live Connect relies on a
**scheduled synchronization process** to ensure local metadata is kept up to date", default interval
**every 5 minutes**. (<https://doc.nuxeo.com/nxdoc/nuxeo-live-connect/>) Because the blob key
carries the cloud file id, the *link* survives a rename; the *metadata* is stale for up to 5
minutes and is then overwritten. There is no rename event, no history of the old name, and the docs
do not address external deletion.

**Alfresco Federation Services / Simflofy** — reconciliation is a **scheduled re-crawl with
timestamp windows**, not a change feed. From the Simflofy job docs: "Incremental Migration
automatically increments query timestamps from the end of the last job run to the beginning of the
current job run", whereas "Simple Migration uses manually entered timestamps". And decisively:
"**Simple Migration doesn't process deletions and content state is not recorded locally** other
than normal Job Auditing." (docs.simflofy.com/jobs/jobs-overview — *domain now dead; quotes via
search index*)

Read that carefully. The reconciliation primitive is a **`modified > lastRunTime` query**. A
timestamp window:
- cannot see deletions at all (a deleted file simply stops appearing),
- cannot distinguish a rename from an edit,
- cannot distinguish a move from anything,
- silently loses changes in the window boundary (hence the existence of a tutorial specifically
  about "**differing timezones**" — a timestamp-window sync that gets the timezone wrong silently
  skips or double-processes a window's worth of files).

**M-Files** — the developer portal documents no change-enumeration interface. Whether a connector
does live query passthrough or maintains an index, and how it reconciles, is per-connector and
undocumented publicly.

**Bottom line on B4: the industry's answer to "the external system renamed a file behind your back"
is a scheduled timestamp-windowed re-crawl.** Nobody in this category consumes the native change
cursors that the sources actually offer, and nobody reconciles rename-vs-delete-plus-create. The
link breaks or goes stale unless the connector happened to key on an opaque source id.

Which is doubly striking given what the sources *do* offer — see §C3.


---

## C. Sync

### C1. Incremental sync with cursors?

**CMIS**: yes, in the spec — the change log token (§0.4). But: `capabilityChanges` may be `none`;
tiers may give ids only; `changesIncomplete=TRUE` means the log may be truncated with no defined
recovery; and there is **no move/rename change type**. SharePoint's own CMIS implementation notes
its change log "support[s] basic create, update, and delete events that are tied to an object ID and
properties" and that "The change log supports paging, so developers can store their own change log
where they want" — i.e. Microsoft's guidance was *keep your own log*.
(<https://learn.microsoft.com/en-us/sharepoint/dev/general-development/content-management-interoperability-services-cmis-in-sharepoint>)

**Alfresco FS / Simflofy**: no cursors. Timestamp windows only (§B4).

**Nuxeo Live Connect**: no cursors. A 5-minute scheduled poll that refreshes metadata (§B4).

**M-Files**: undocumented publicly.

So the honest answer: **the ECM category specified a cursor in 2013 and then largely didn't build
one.** The federation products that shipped use `modified > timestamp`.

### C2. How are external deletions detected?

- **Alfresco FS / Simflofy**: for Simple Migration, they aren't — "Simple Migration doesn't process
  deletions". Incremental jobs increment timestamps, but a timestamp window inherently cannot
  observe absence. Deletion detection therefore requires a full enumeration diff, which the docs do
  not describe as a first-class job type.
- **Nuxeo Live Connect**: docs do not state. The blob becomes unresolvable at read time — a lazy,
  accidental detection at the moment a user tries to open the file.
- **M-Files**: docs do not state.
- **CMIS**: `deleted` is a defined ChangeType (§2.1.15.4), so a compliant change log *can* report
  it — but the log may be truncated and the capability may be `none`.

**Nobody in this category implements tombstones for external deletions.** The failure mode is a
dangling reference discovered on read.

### C3. What the external sources actually offer (and the ECMs ignore)

This matters because it shows our thesis is buildable on primitives that exist today, and that the
ECM category simply predates or ignores them.

**Microsoft Graph `driveItem: delta`** — a real cursor with real semantics, and Microsoft's own
guidance is exactly our thesis:

> "The `parentReference` property on items won't include a value for **path**. This occurs because
> renaming a folder doesn't result in any descendants of the folder being returned from **delta**.
> **When using delta you should always track items by id**."

> "The delta feed shows the latest state for each item, not each change. If an item were renamed
> twice, it would only show up once, with its latest name."

> "The same item may appear more than once in a delta feed, for various reasons. You should use the
> last occurrence you see."

Deletions: "Deleted items are returned with the `deleted` facet. Items with this property set
should be removed from your local state." Note "should be removed" — Microsoft assumes a mirror,
not a tombstone store. Ours is the deliberate divergence.

Resync: "There may be cases when the service can't provide a list of changes for a given token …
the service returns an `HTTP 410 Gone` error … and a `Location` header containing a new nextLink
that starts a fresh delta enumeration from scratch", with error codes `resyncChangesApplyDifferences`
and `resyncChangesUploadDifferences`. The general delta-query doc adds: "Delta tokens are only valid
for a specific period before the client application needs to run a full synchronization again", and
"Your application must be prepared for **replays**".
(<https://learn.microsoft.com/en-us/graph/api/driveitem-delta>,
<https://learn.microsoft.com/en-us/graph/delta-query-overview>)

Also: `?token=latest` gets a cursor without a full enumeration; and on OneDrive for Business /
SharePoint you may pass a **timestamp** as the token — a documented degraded fallback.

**Dropbox** — the primitives exist, but the *documented sync algorithm is path-keyed*, which is
precisely the trap. From the API spec (`files.stone`):

- `FileMetadata.id` — "A unique identifier for the file." Typed `alias FileId = String(pattern="id:.+")`,
  and `PathOrId` accepts `id:...` wherever a path is accepted — so a Dropbox file can be addressed
  by id, i.e. the id is location-independent.
- `FileMetadata.content_hash` — "A hash of the file content. This field can be used to verify data
  integrity." A SHA-256-based block hash. **A content address, free, from the source.**
- `FileMetadata.rev` — "A unique identifier for the current revision of a file … can be used to
  detect changes and avoid conflicts."
- `ListFolderContinueError.reset` — "Indicates that the cursor has been invalidated. Call
  `list_folder` to obtain a new cursor." (Same as Graph's 410.)
- `struct DeletedMetadata extends Metadata` — "Indicates that there used to be a file or folder at
  this path, but it no longer exists." **`DeletedMetadata` carries a path and no id.**

And Dropbox's own recommended algorithm, verbatim:

> "For each `DeletedMetadata`, if your local state has something at the given path, remove it and
> all its children. If there's nothing at the given path, ignore this entry."

**This is the exact instruction that destroys derived AI work.** A Dropbox move arrives as
`DeletedMetadata(old path)` + `FileMetadata(new path, same id)`. Follow Dropbox's documented
algorithm and you delete the old node and its children (including any derived work) and create a
fresh one. The `id` field that would let you join them is right there in the payload and the
official algorithm never mentions it. Our design is precisely "join on `id`, tombstone instead of
remove".
(<https://github.com/dropbox/dropbox-api-spec/blob/master/files.stone>)

**Nextcloud/ownCloud** — `oc:fileid` is available via PROPFIND as a Nextcloud extension property,
but it is **not a safe durable identity**: the Nextcloud desktop client's own issue tracker records
that "ocId is not unique across logical paths by design, as a file shared with the user multiple
times can be mounted at multiple paths, with every mount point reporting the same ocId because it
references the same file content; only the path differs", and "no server-issued identifier is
unique per item-in-the-local-file-provider-domain."
(<https://github.com/nextcloud/desktop/issues/10106>,
<https://docs.nextcloud.com/server/stable/developer_manual/client_apis/WebDAV/basic.html>)
So for Nextcloud our identity key must be `(fileid, mount/path-scope)`, not `fileid` alone.

**Plain WebDAV** — no file id, no change feed, no content hash. Identity must be synthesised from
`(path, ETag, content hash we compute ourselves)`. This is the hardest source and the one that most
justifies a content-addressed layer of our own.

**Summary table of source primitives:**

| Source | Stable id across move/rename | Change cursor | Deletes reported | Content hash provided |
|---|---|---|---|---|
| SharePoint / OneDrive (Graph) | Yes (`driveItem.id`) | Yes (`deltaLink`, 410 resync) | Yes (`deleted` facet) | No (`quickXorHash`/`sha256Hash` on some drives) |
| Dropbox | Yes (`id:...`) | Yes (`cursor`, `reset` error) | Yes, but **path-only** (`DeletedMetadata`) | **Yes** (`content_hash`) |
| Nextcloud/ownCloud | Partially (`oc:fileid`, not path-unique) | No true cursor (activity API approximation) | Via enumeration diff | No |
| WebDAV (plain) | No | No | No | No |


---

## D. History & versioning

### D1. Versioning model

CMIS is covered in §0.5 (version series, immutable versionSeriesId, PWC, semantically-empty
major/minor). Vendor notes:

- **Alfresco**: `cm:versionable` aspect, version store, major/minor labels (1.0/1.1), checkout
  creates a working copy. Same shape as CMIS because Alfresco co-authored CMIS.
- **Nuxeo**: checkin/checkout with major/minor increments; versions are separate documents sharing
  a version series. Live Connect additionally does *native* versioning: "a versioning order is sent
  to the backend so as to make a version of the file on the backend" — with the documented caveat
  that only non-native Google Drive documents create backend revisions.
- **SharePoint's CMIS producer**: "CMIS versioning is identical to document versioning in SharePoint
  Server — major and minor versioning and check in and check out operations are supported in CMIS
  for documents only. Folders cannot be versioned."
- **M-Files**: versions objects natively; docs do not state how external/unmanaged object versions
  are produced beyond exposing an `ExternalRepositoryObjectVersionID` slot.

**What to take:** the *version series* concept (a stable series id + N immutable version members)
is the right primitive and is worth stealing outright. The *PWC/checkout* concept is not — it
presupposes write ownership.

### D2. Location / path history — does any ECM track where a document has been?

**No. This is a genuine gap, and the clearest "nobody built this" finding in the report.**

- **CMIS**: no. Path is computed from live parentage (§2.1.5.3). There is no historical path
  property, and no `moved` change type to reconstruct one from.
- **Alfresco**: the *audit service* records operations, and a move generates audit entries, so a
  move history is *reconstructible from the audit log* if auditing is enabled and retained. But it
  is an ops/compliance log, not a queryable first-class property of the node — you cannot ask
  "where did this document used to live" as a content query.
- **Nuxeo**: same shape — audit/event log, not modelled history.
- **M-Files**: the question is close to meaningless, since there is no path. But it does not track
  the history of the *property values* that determine view membership as a location history either.

So: no ECM in this set treats "where has this document been" as first-class, queryable state. Our
tombstone-plus-path-history model is not reinvention; it is a genuine addition. It is also
*cheap* — once you key on a durable id and record every observed path with a validity interval,
you get it almost for free, which suggests the reason nobody did it is that nobody keyed on a
durable external id in the first place.

### D3. Tombstones vs hard delete; retention

- **CMIS**: `deleteObject`, `deleteTree`, and `deleteAllVersions`. §2.1.16 adds **Retentions and
  Holds** (a CMIS 1.1 addition: "Services for requiring a document to not be deleted for a period
  of time or indefinitely"). But retention is a *prohibition on deletion*, not a tombstone — it
  prevents the delete rather than recording it. The change log has a `deleted` ChangeType, which is
  the closest thing to a tombstone, and it is subject to truncation (`changesIncomplete`).
- **Alfresco**: soft delete to `archive://SpacesStore` (the trashcan) with restore, plus Alfresco
  Governance Services (Enterprise-gated) for records retention. Trash is a real tombstone-ish
  mechanism — **for native content**. Nothing analogous exists for "the external file went away".
- **Nuxeo**: trash facet, then hard delete; retention/legal hold in the enterprise/records module.
- **M-Files**: objects are marked deleted and destroyable separately.

**The consistent pattern: every one of these has decent tombstone semantics for content it owns,
and none for federated content.** An external delete is not modelled as an event at all; it
manifests as a reference that fails to resolve.

---

## E. Derived content

### E1. Renditions/transforms — keyed to content, or to the node?

**Keyed to the node. Confirmed in source code, not just docs.**

The CMIS spec already says so (§2.1.4.2): "Renditions are specific to the version of the document
or folder and may differ between document versions."

**Alfresco** — the strongest evidence in this report, from `alfresco-community-repo`:

1. Renditions are **child nodes of the source node**. `RenditionService2Impl` calls
   `nodeService.createNode(sourceNode, RenditionModel.ASSOC_RENDITION, assocName, ...)` and logs
   "Created … rendition node … as a child of " the source. The rendition node carries
   `ASPECT_RENDITION2` and `ASPECT_HIDDEN_RENDITION`.
   (<https://github.com/Alfresco/alfresco-community-repo/blob/master/repository/src/main/java/org/alfresco/repo/rendition2/RenditionService2Impl.java>)

2. The staleness check is **not a content hash**. It is the Java `String.hashCode()` of the
   contentUrl concatenated with the mimetype:

   ```java
   private int getSourceContentHashCode(ContentData contentData) {
       int hashCode = SOURCE_HAS_NO_CONTENT;
       if (contentData != null) {
           // Originally we used the contentData URL, but that is not enough if the mimetype changes.
           String contentString = contentData.getContentUrl() + contentData.getMimetype();
           ...
           hashCode = contentString.hashCode();
   ```

   The property is literally named `cm:contentHashCode` (`PROP_RENDITION_CONTENT_HASH_CODE`), which
   invites the assumption that it hashes content. It does not. It hashes the *storage location
   string*.

3. And the contentUrl is **not content-addressed**. From `TimeBasedFileContentUrlProvider`:

   > "Default Content URL provider for file stores. Content URL format is
   > **store://year/month/day/hour/minute/GUID.bin**"

   — a timestamp path plus `GUID.generate()`.
   (<https://github.com/Alfresco/alfresco-community-repo/blob/master/repository/src/main/java/org/alfresco/repo/content/filestore/TimeBasedFileContentUrlProvider.java>)

**Therefore, in Alfresco:** upload the same bytes twice and you get two content items with two
different contentUrls, two different "content hash codes", and **two independently generated
rendition sets and two independently executed transforms**. "Process identical content once" is
architecturally impossible in core Alfresco. Content deduplication exists only as a third-party
community add-on (Acosix `alfresco-simple-content-stores`, whose `deduplicatingFacadeStore`
generates hash-based URLs like
`store://e3b0/c442/98fc/e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`, and
which "can only be used with backing store(s) which allow the content URL to be externally provided
/ forced for new content files").
(<https://github.com/Acosix/alfresco-simple-content-stores/blob/master/docs/DeduplicatingStore.md>)

The one thing Alfresco gets right for us: since contentUrl doesn't change on rename, **a rename
does not invalidate Alfresco renditions.** Good. But that is a side effect of node-keying, not a
designed guarantee, and it does not extend to identity across an *external* rename.

**Nuxeo** — materially better on this axis. The default blob provider "stores files on the local
filesystem at a configurable location and with **filenames based on their hash (digest)**", with a
configurable `digest` (MD5, SHA-256) and directory `depth`.
(<https://doc.nuxeo.com/nxdoc/file-storage-configuration/>) So Nuxeo's binary store **is
content-addressed and does dedupe storage.** But note the limit: the *blob* is content-addressed
while the *derived artifacts* (thumbnails, conversions, previews) are attached to the document and
its version. Nuxeo dedupes bytes; it does not, on the evidence in the docs, key conversions by
digest such that two documents with identical content share one conversion. Storage dedupe ≠
compute dedupe. **This is the single most valuable distinction for our design: Nuxeo proves the
content-addressed store half; nobody has done the content-addressed *derived work* half.**

**M-Files**: docs do not state how derived artifacts are keyed.

### E2. Is AI enrichment pluggable today (2026)?

Yes, but always as a *transform/enrichment stage in the ingest pipeline*, which means it inherits
the node-keyed semantics above.

- **Alfresco Intelligence Services**: "an add-on module that adds AI capabilities to Alfresco
  Content Services, using Amazon AI Services including Amazon Comprehend, Amazon Rekognition, and
  Amazon Textract **as an additional AI Transform Engine**."
  (<https://docs.alfresco.com/intelligence-services/1.1/>) Note the architecture: AI is modelled as
  a *transform engine* producing *renditions*. That is a genuinely good idea — and it means AI
  output is keyed to `(node, version)` and cannot be shared between identical content. It is also
  Enterprise-gated and hard-coupled to AWS.
- **Nuxeo**: `nuxeo-ai` addon plus "Nuxeo Insight" (a hosted service for custom model training).
  Enrichment is pluggable via enrichment services on the pipeline.
- **Hyland, Aug 2025**: announced open-sourcing a next-gen repository unifying "Nuxeo's performance
  architecture with Alfresco's transformation engine", described as "truly AI-ready, featuring
  built-in semantic indexing and search capabilities" with "built-in vector search for AI".
  (<https://www.hyland.com/en/company/newsroom/hyland-reveals-content-innovation-cloud-repository>)
  **This is the closest thing to a direct competitor on the horizon** and should be watched — but
  it is cloud-first, and as of this writing it is an announcement of intent, not shipped
  self-hostable software.
- **M-Files**: IML's second half is "Intelligence Services" that "analyze files and suggest metadata
  values" — a pluggable enrichment interface, and notably one that runs over *external* content too.
  (<https://developer.m-files.com/Intelligent-Metadata-Layer/>)

**Nobody keys AI output to content.** Every implementation keys it to a node/version, so identical
content is embedded, extracted and summarised once per copy.


---

## F. Practicalities

### F1. Licensing and self-hostability

**Alfresco Community Edition is alive and viable in 2026.** Latest is **Community Edition 26.2
(July 2026)**, the second of the 26.x family. Notably 26.2 "drops support for Apache Solr and
introduces Alfresco Search Community, a search module that indexes the repository into a standard
OpenSearch or Elasticsearch cluster", shipping GA and "intended for production use". Solr-based
search reaches EOL with ACS 26.1 (~March 2026).
(<https://connect.hyland.com/t5/alfresco-blog/alfresco-community-edition-26-2-release-notes/ba-p/499848>,
<https://connect.hyland.com/t5/alfresco-blog/the-definitive-guide-to-alfresco-search-community/ba-p/500354>)

Enterprise-gated, i.e. **not** available to us: Alfresco Digital Workspace, Search Enterprise,
Governance Services (records/retention), Enterprise Viewer, SAP connectors, Process Services, and
Alfresco Intelligence Services. And critically: **Alfresco Federation Services is a separately
licensed Enterprise add-on** — the admin UI has a "Licenses / Add a License Key" screen. So the one
component in the Alfresco world that does what we want is the one component we cannot self-host.

**Nuxeo** is the more permissive of the two: the platform is **Apache 2.0** on
<https://github.com/nuxeo/nuxeo>, and Nuxeo's own position is that "There is no non-open source
'enterprise' version of these products… the 'open source versions' are already 'enterprise-ready'".
LTS 2025.0 shipped, with hotfix trains through 2025.13+ — actively maintained.
(<https://doc.nuxeo.com/nxdoc/licenses/>, <https://doc.nuxeo.com/nxdoc/nuxeo-server-release-notes/>)
Caveats: Hyland acquired Nuxeo in 2021; the commercial motion is Nuxeo Online Services / Content
Innovation Cloud; and the *federation* addon depends on Simflofy, which is not open source. So
Nuxeo-the-repository is genuinely self-hostable; Nuxeo-the-federation-story is not.

**Documentation decay is a real risk signal.** `docs.simflofy.com` has been taken offline entirely
(NXDOMAIN), `docs.alfresco.com` 301-redirects into a JavaScript-only Hyland portal that is not
machine-readable, and Apache Chemistry — the reference implementation of CMIS for Java, .NET, Python
and PHP — **was retired in February 2022 and moved to the Apache Attic in July 2022**.
(<https://attic.apache.org/projects/chemistry.html>) Building on this stack means building on a
knowledge base that is actively being withdrawn from the public web.

**M-Files** is proprietary, on-premises or cloud, no community/free tier. The IML connector SDK is a
Visual Studio C# template on a public developer portal, but connectors are sold as catalog items and
the ecosystem is partner-mediated. Not an option for a self-hosted open system.

**OpenText / Documentum** — proprietary, expensive, and product documentation is behind a customer
login. This report makes no specific claims about OpenText internals because it could not read
primary sources; treat any OpenText claim elsewhere as unverified.

### F2. Operational weight

Rough, honest shape of what it takes to run these:

- **Alfresco Community 26.x**: repository (Java/Tomcat) + PostgreSQL + ActiveMQ + Alfresco Search
  Community → **an OpenSearch/Elasticsearch cluster** + Transform Service (multiple containers:
  transform-core-aio or per-engine) + Share or ADW UI + a content store volume. Realistically
  6–10 containers and 8–16 GB RAM before any content. This is a heavyweight JVM platform.
- **Nuxeo LTS 2025**: Nuxeo server (Java) + PostgreSQL or MongoDB + Elasticsearch/OpenSearch +
  Kafka (for stream processing / nuxeo-ai) + Redis + a binary store. Comparable weight, arguably
  heavier if you enable the stream/AI pipeline.
- **Alfresco Federation Services / Simflofy**: adds its own service plus **MongoDB** (job/config
  state) and typically Elasticsearch + Kibana for the reporting layer, on top of the ECM.
- **M-Files**: Windows Server, MSSQL, proprietary vault service.

For contrast, our thesis targets a layer that is *not* an ECM: no authoring UI, no workflow engine,
no write path, no checkout. That removes most of the above. The weight of these systems is largely
the weight of being a *system of record*, which we explicitly are not.

### F3. Is CMIS alive in 2026?

**Effectively dead as a living standard; residually alive as a legacy endpoint.** The evidence is
unambiguous:

1. **The OASIS CMIS Technical Committee was closed by TC Administration on 09 May 2017.** CMIS 1.1
   (2013) is the last version and there will not be another.
   (<https://www.oasis-open.org/committees/tc_home.php?wg_abbrev=cmis>)
2. **Apache Chemistry — the reference client/server implementations (OpenCMIS, DotCMIS, cmislib,
   phpclient, CMIS Workbench) — was retired in February 2022 and moved to the Attic in July 2022.**
   (<https://attic.apache.org/projects/chemistry.html>) If you build a CMIS client in 2026 you build
   on retired libraries.
3. **SharePoint Online does not support CMIS. Full stop.** Microsoft's own documentation:
   > "CMIS is not supported in SharePoint Online."
   and the on-prem story is barely better:
   > "In SharePoint, the SharePoint CMIS Producer is available but turned off by default on all
   > on-premises sites."
   and it never advanced past CMIS 1.0:
   > "CMIS 1.1 is not supported in SharePoint"
   Also: "lists are not supported in the SharePoint CMIS Producer", policy and relationship object
   types are unsupported, joins are unsupported, and "Inbound OAuth is not supported" — so even the
   on-prem producer cannot be reached with modern auth. Docs last meaningfully updated 2022.
   (<https://learn.microsoft.com/en-us/sharepoint/dev/general-development/content-management-interoperability-services-cmis-in-sharepoint>)
4. **None of our target sources speak CMIS.** Dropbox: no. Nextcloud/ownCloud: no. Plain WebDAV: no.
   Google Drive: no. The only CMIS endpoints still shipping are inside ECM products themselves
   (Alfresco, Nuxeo, Documentum, some IBM/SAP) — i.e. CMIS is now a *migration-off-legacy-ECM*
   protocol, not a federation protocol.

**Practical conclusion:** implementing a CMIS *client* buys us almost nothing for our stated
sources. Implementing a CMIS *server* over our own store is a cheap, optional interop story for
enterprises with legacy ECM tooling — worth maybe a day, worth zero for the core thesis. **Steal
CMIS's concepts, not its wire protocol.**


---

## G. Verdict

### G1. Has this industry already solved durable identity for federated external content?

**PARTIALLY — and the partial is asymmetric in a way that matters.**

Decompose the claim into five properties:

| Property | Solved by prior art? | Strongest evidence |
|---|---|---|
| Durable identity for content the system **owns** | **YES, thoroughly, 20 years ago** | CMIS `versionSeriesId` "unique, system-assigned, and immutable" (§2.1.13.1); Alfresco nodeRef; M-Files `(objectTypeID, objectID)` over a **pathless** store |
| Identity **decoupled from location** as a design principle | **YES** | M-Files has no folder hierarchy at all — folders are saved metadata queries. CMIS computes paths from parentage (§2.1.5.3). |
| A **slot** for external identity | **YES** | M-Files `(ExternalRepositoryName, ExternalRepositoryObjectID, ExternalRepositoryObjectVersionID)`; Simflofy MIP `contentUrl = connectorId://documentId` |
| **Reconciliation** when the external source renames/moves/deletes | **NO** | Simflofy: "Incremental Migration automatically increments query timestamps"; "Simple Migration doesn't process deletions". Nuxeo: a 5-minute scheduled metadata poll. M-Files: undocumented. Nobody consumes a change cursor; nobody distinguishes rename from delete+create; nobody tombstones an external delete. |
| **Derived work keyed to content** rather than to node/version | **NO — and the spec forbids the idea** | CMIS §2.1.4.2: "Renditions are specific to the version of the document". Alfresco: renditions are child nodes; the "content hash code" is `(contentUrl + mimetype).hashCode()` over a `store://…/GUID.bin` URL — so byte-identical content never shares a rendition. Nuxeo dedupes *storage* by digest but not *derived work*. |

So the industry solved **identity** and did not solve **reconciliation** or **content-addressed
derived work**. Restating our thesis against that: the "durable identity" part is well-trodden prior
art we should copy rather than invent. The genuinely unsolved parts are:

1. **Reconciliation over read-only external sources using native change cursors**, distinguishing
   rename/move from delete+create by joining on the source's own opaque id.
2. **Tombstones for external deletions** (nobody models this at all — the failure mode everywhere
   is a dangling reference discovered at read time).
3. **Location history as first-class queryable state** (§D2: nothing in this set has it).
4. **Derived work keyed to a content hash**, so identical content is processed once and survives any
   amount of renaming, moving, or duplication.

Item 4 is the sharpest differentiator, and item 1 is the highest-risk engineering.

### G2. Why hasn't the ECM industry produced this?

Six reasons, roughly in order of explanatory power. None of them is "they weren't smart enough."

**1. They were built to be the system of record, so federation was always a migration ramp.**
This is the big one. Every product here monetises *custody*. Look at how the vocabulary gives it
away: the Simflofy/Alfresco Federation job types are called **migrations** — "Simple Migration",
"Incremental Migration" — and in-place federation is configured by *unchecking* "Include Binary" on
a migration job. Federation is literally a migration with the copy step disabled. M-Files' term for
adopting external content is **"promote"**, and promotion is what turns an object into "a
first-class citizen." Nuxeo's Federation Framework docs frame migration as what you do "when
decommissioning external systems." The strategic purpose of in-place federation in all three is to
let a customer *start* federating and *end up* migrated. If your telos is eventual custody, then
investing in perfect long-term reconciliation with a source you intend to retire is investing in
the wrong end of the funnel. A "we will never own your files, ever" layer is not a step on that
path — it is a rejection of the business model.

**2. Read-write is the requirement that poisons the well.**
Every system here is read-write over federated content (§A3). Once you accept writes, you inherit
conflict resolution, locking, and the CMIS checkout/PWC apparatus, and your engineering budget goes
there. Read-write also *justifies* polling rather than event-consumption: if you are the write path,
you already know about most changes, so the external-change case degrades to a low-priority
backstop — hence a 5-minute metadata poll and a timestamp-window crawl. **Our read-only constraint
is not a limitation; it is the simplification that makes correct reconciliation affordable.** We
have exactly one job — observe faithfully — and can spend the whole budget on it.

**3. The era. These architectures predate the primitives they would need.**
CMIS 1.1 was ratified in 2013 and the TC closed in 2017. Alfresco's content store URL format
(`store://year/month/day/hour/minute/GUID.bin`) and its rendition model long predate that. Microsoft
Graph's `driveItem: delta` with `deleted` facets and 410-resync semantics, and Dropbox's `id:` +
`content_hash` + `reset` cursor, are the primitives that make our design tractable — and they
weren't there, or weren't uniform, when these systems were designed. The federation add-ons
therefore standardised on the lowest common denominator available across 60+ heterogeneous
connectors: **`modified > lastRunTime`**. That is a rational choice for 60 connectors in 2015 and a
bad choice for 4 connectors in 2026. We can afford to consume each source's *best* primitive
because we are targeting few sources, not sixty.

**4. Derived content was cheap, so content-addressing it had no ROI.**
The economics of the rendition era: a thumbnail and a PDF preview cost milliseconds of CPU. If two
copies of a file each get their own thumbnail, who cares — storage was the scarce resource, which is
exactly why Nuxeo content-addressed its *binary store* (bytes were expensive) but not its
*conversions* (compute was cheap). Alfresco's `getSourceContentHashCode()` hashing the *storage URL*
rather than the *bytes* is the perfect fossil of this worldview: the only question worth answering
was "is this rendition stale?", never "has anyone, anywhere, already computed this?" LLM extraction,
summarisation and embedding invert that economics completely — derived work is now the expensive
artifact, often more expensive than the document, and often irreproducible at the same cost. **The
value of content-addressed derived work is a 2023+ phenomenon. There was no reason to build it
before, and that is the real reason it doesn't exist.**

**5. Incentives inside the connector boundary.**
M-Files' design is instructive: it defines the right *slot* (`ExternalRepositoryObjectID`) and then
delegates filling it to third-party connector authors, with no documented requirement that the id be
path-independent and no reconciliation contract. Connectors are sold individually through a catalog
by partners. Nobody in that value chain is paid for cross-connector identity guarantees — the
platform vendor sells the platform, the partner sells the connector, and "your extraction survived a
Dropbox rename" is nobody's line item. The same dynamic explains Simflofy: 60+ connectors is a
*sales* asset, and connector breadth and per-connector semantic depth are directly competing uses of
engineering budget. **Breadth was the winning strategy for their market; depth is the only viable
strategy for ours.**

**6. Consolidation removed the last plausible builder.**
Alfresco and Nuxeo are both Hyland now. Simflofy is Hyland. The federation products of the two
leading open-source ECMs are the *same OEM'd engine*. CMIS's TC is closed and Apache Chemistry is in
the Attic. Hyland's Aug 2025 announcement — open-sourcing a repository unifying "Nuxeo's performance
architecture with Alfresco's transformation engine" with "built-in vector search for AI" — shows
they see the AI-native direction, but it is a **cloud** repository, announced as intent. The
consolidated incumbent's incentive is to move customers into its cloud, not to ship a self-hosted
read-only federation layer that helps customers *keep* their content in Dropbox and SharePoint
forever. **The thing we are describing is directly adverse to the only remaining vendor's interest.**

**Synthesis.** This is not an unnoticed problem; it is a **misaligned** one. The ECM industry has
the identity theory (M-Files, CMIS version series) and lacks the reconciliation engineering, because
custody-oriented economics made reconciliation a transitional concern and made derived work cheap.
The two things that changed are (a) sources now expose good change cursors and stable ids, and (b)
derived work became the expensive artifact. Our thesis sits exactly in the gap those two changes
opened, and it is defensible precisely because closing it requires *renouncing* custody — which the
incumbents cannot do.

### G3. What to steal outright

Ordered by value.

**1. Version series (CMIS §2.1.13.1) — steal the shape exactly.**
A stable, system-assigned, immutable **series id** plus N immutable version members, where "latest"
is derived (§2.1.13.2: most recent modification date; "When the latest version … is deleted, a
previous version … becomes the latest version"). *What it buys us:* the vocabulary for "this is the
same document across content changes", which is the level at which derived work and user annotations
should hang. Our `file identity` = their `versionSeriesId`; our per-observation records = their
version members. **Do not** steal PWC/checkout (write-ownership) or major/minor (§2.1.13.4: "does
not define any semantic/behavioral differences" — a label pretending to be a concept).

**2. Change-log token as a first-class, per-source, resumable cursor — with `changesIncomplete`
baked in from day one.**
CMIS's design is right (an opaque token from `getRepositoryInfo`, §2.1.15.2–3) and its honesty is
the valuable part: `changesIncomplete=TRUE` admits the log may be truncated. Graph makes it concrete
(`410 Gone` + `resyncChangesApplyDifferences`, "Delta tokens are only valid for a specific period"),
as does Dropbox (`ListFolderContinueError.reset`). *What it buys us:* a cursor type that is **an
enum, not a string** — `Cursor { Token(opaque) | Timestamp(t) | RequiresFullRescan }` — plus a
mandatory, tested full-rescan-and-diff path. Every source we target has a documented cursor-invalidation
mode; make it a routine code path, not an incident. Also steal Graph's `?token=latest` (subscribe
without a full enumeration) and its documented **replay** tolerance ("Your application must be
prepared for replays") — every apply must be idempotent.

**3. Content-addressed storage of *derived work*, keyed by content digest — the one thing to build
that nobody has.**
Nuxeo proves half of it: the default blob provider stores "filenames based on their hash (digest)".
Dropbox hands us the digest for free (`content_hash`). Alfresco shows the anti-pattern in
source (`(contentUrl + mimetype).hashCode()` over `store://…/GUID.bin`). *What it buys us:* the
"identical content processed once" property, and — more valuable — **derived work that is
automatically immune to rename, move, and duplication**, because it was never keyed to a location or
a node in the first place. Concretely: two tables, `content(digest → extraction, summary,
embeddings)` and `file_identity(source, external_id) → digest history`. Renames touch only the
second; derived work lives in the first and never moves. This inverts the ECM model (node owns
rendition) and is the core of the design.

**4. M-Files' pathless store: path as a projection, never as state.**
Folders as saved metadata queries; identity as `(type, id)`; no path in the storage model. *What it
buys us:* renames and moves become *property updates on a projection*, structurally incapable of
touching identity or derived work. Steal also the **unmanaged → promoted** distinction — a cheap
observed record vs. an enriched one the user has invested in — which gives a natural tiering for
"what deserves expensive AI processing" and a natural answer to "what must never be lost."

**5. Object types + secondary types (CMIS §2.1.3, §2.1.9).**
Primary type is fixed and classifies the object; secondary types are "a named marking that may add
extra properties … Applying a secondary type to an object adds the properties defined by this type
… Removing a secondary type removes the properties." *What it buys us:* the right model for AI
enrichment — each enrichment (OCR'd, summarised, embedded-with-model-X) is a **removable, additive
marking** carrying its own property set, versionable and revocable independently of the document.
This is a much better fit than columns on a documents table, and it makes "re-embed everything with
a new model" a bounded operation. Alfresco's equivalent is *aspects*; same idea, and Alfresco
Intelligence Services' choice to model AI as "an additional AI Transform Engine" producing
renditions is worth stealing at the pipeline level (enrichment as a pluggable transform stage) even
though we must reject its node-keying.

**6. Renditions as a named, kind-tagged, multi-representation set (CMIS §2.1.4.2).**
Each rendition has `streamId`, `mimeType`, `length`, `kind` (`cmis:thumbnail`), optional
`height`/`width`. *What it buys us:* a ready-made schema for "the N derived representations of this
content" — thumbnail, extracted text, markdown, summary, embedding — addressed by kind rather than
hardcoded per type. Steal the schema; **re-key it from `(object, version)` to `digest`.** That
single substitution is arguably the whole product.

**7. Retention/hold as a prohibition distinct from a tombstone (CMIS §2.1.16), plus Alfresco's
archive store.**
Alfresco soft-deletes into `archive://SpacesStore` with restore. *What it buys us:* the correct
three-state model we should implement explicitly — `live` / `tombstoned (source says gone, derived
work retained, restorable)` / `purged (operator-initiated, irreversible)` — with retention as an
orthogonal *prohibition on transitioning to purged*. All three exist for native content in these
products; none exists for federated content. Extending it to federated content is our addition.

**8. Explicit capability negotiation per source (CMIS `capabilityChanges`, `capabilityRenditions`,
`capabilityPWCUpdatable`, `changesIncomplete`).**
CMIS's most underrated design decision: a repository *declares* what it can do, and clients degrade
explicitly. *What it buys us:* a per-connector capability descriptor —
`{ stable_id: yes|scoped|no, change_cursor: token|timestamp|none, reports_deletes: bool,
content_hash: provided|must_compute }` — that makes the Nextcloud caveat (`oc:fileid` not unique
across mount paths) and the WebDAV case (no id, no cursor, no hash) *declarative degradations*
rather than surprises in production. Given the source matrix in §C3 varies on every axis, this is
not optional.

**Do not steal:** the CMIS wire protocol (TC closed 2017, Chemistry in the Attic 2022, no target
source implements it — §F3); PWC/checkout; major/minor version labels; timestamp-window
reconciliation; and the assumption that you will eventually own the bytes.
