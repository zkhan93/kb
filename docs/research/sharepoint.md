# Microsoft Graph — Read-Only Document Sync Connector (SharePoint Online + OneDrive), Python

Research date: 2026-08-21. All statements verified against live `learn.microsoft.com` pages; URLs cited per section.
API version targeted: **Graph v1.0** (`https://graph.microsoft.com/v1.0`). Beta noted only where it matters.

---

## 1. AUTH — app-only (client credentials) for a background daemon

### 1.1 The flow

OAuth 2.0 client credentials grant. No user, no refresh token.

```
POST https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token
Content-Type: application/x-www-form-urlencoded

client_id={appId}
&scope=https%3A%2F%2Fgraph.microsoft.com%2F.default
&client_secret={secret}
&grant_type=client_credentials
```

Response:

```json
{ "token_type": "Bearer", "expires_in": 3599, "ext_expires_in": 3599, "access_token": "eyJ0..." }
```

Key facts (from `/graph/auth-v2-service`):

- `scope` **must** be `https://graph.microsoft.com/.default` — this is the "all app-level permissions the admin consented to" marker. You cannot request individual scopes in the client-credentials flow.
- Tokens are ~**3600s** (`expires_in: 3599`). `ext_expires_in` is the resiliency extension used when the STS is degraded.
- **There is no refresh token.** You re-run the client-credentials request. MSAL Python does this for you and caches in-memory.
- Credential options: client secret, **certificate** (recommended for daemons — no rotation cliff at 24 months, and Entra caps secret lifetime), or federated identity credential (workload identity — best if you run in Azure/AKS/GitHub Actions).

### 1.2 Admin consent

- Application permissions **always** require admin consent. Non-negotiable.
- Consent is granted either in the Entra admin center (**API permissions → Grant admin consent**) or via the `/adminconsent` endpoint:
  `GET https://login.microsoftonline.com/{tenant}/adminconsent?client_id=...&state=...&redirect_uri=...`
  Success redirects back with `admin_consent=True&tenant={guid}&state=...`.
- **Critical operational gotcha, quoted from the docs:** "When you change the configured permissions, you must also repeat the admin consent process. Changes made in the app registration portal aren't reflected until an authorized administrator ... reconsents to the app." Adding `Sites.Read.All` later silently does nothing until reconsent.
- The app-only grant is tied to (tenant, application) — not to the consenting admin. Revoking the admin's account does not revoke the app.

### 1.3 The three permission choices for read-only file access

| Permission | Blast radius | Grant model | Use when |
|---|---|---|---|
| `Files.Read.All` | **Every file in every OneDrive and every SharePoint document library in the tenant.** | Single admin consent → immediately live | Tenant-wide crawler/indexer where scoping is genuinely tenant-wide |
| `Sites.Read.All` | Every SharePoint site, incl. list/library **metadata**, `GET /sites` enumeration, list items, columns | Single admin consent → immediately live | You need site enumeration and the **lists** API (custom columns, content types), not just file bytes |
| `Sites.Selected` | **Nothing by default.** Only site collections explicitly granted, at an explicit role | Consent **+** per-site `POST /sites/{id}/permissions` | Default choice for a connector onboarded per-customer / per-site |

Notes and tradeoffs:

- `Files.Read.All` alone does **not** let you enumerate sites. `GET /sites` needs `Sites.Read.All` (or higher). So a tenant-wide SharePoint crawler realistically needs `Sites.Read.All`; `Files.Read.All` is the OneDrive-centric one.
- The `driveItem: delta` reference lists **Application** permissions as: least privileged `Files.Read.All`; higher privileged `Files.ReadWrite.All`, `Sites.Read.All`, `Sites.ReadWrite.All`. So `Sites.Read.All` alone is sufficient for delta on a SharePoint drive.
- If you want to read **permissions/sharing** at scale with the `Prefer: deltashowsharingchanges` optimization, Microsoft's own scan guidance says you need **`Sites.FullControl.All`**. That is a read-only connector asking for full control — a real and unpleasant tradeoff. Decide explicitly whether permission-change tracking is worth it. (Verbatim from the delta reference: "In order to process permissions correctly your application will need to request **Sites.FullControl.All** permissions.")

### 1.4 How `Sites.Selected` actually works

From `/graph/permissions-selected-overview`. There is now a **family** of Selected scopes, not just `Sites.Selected`:

| Scope | Granularity |
|---|---|
| `Sites.Selected` | site collection |
| `Lists.SelectedOperations.Selected` | a specific list / document library |
| `ListItems.SelectedOperations.Selected` | specific list items / folders / files |
| `Files.SelectedOperations.Selected` | specific files or library folders |

(`*.SelectedOperations.Selected` is just newer naming; functionally the same shape as `Sites.Selected`.)

Access requires **all three** of:

1. Entra consent for the Selected scope (application or delegated — both modes now supported).
2. An explicit grant on the resource: `POST /sites/{siteId}/permissions` (or `/lists/{listId}/permissions`, `/lists/{id}/items/{id}/permissions`, `/drives/{id}/items/{id}/permissions`) with a role.
3. A token that actually carries that scope.

Grant body:

```json
POST /v1.0/sites/{siteId}/permissions
{
  "roles": ["read"],
  "grantedToIdentities": [
    { "application": { "id": "{appId}", "displayName": "Doc Sync Connector" } }
  ]
}
```

Roles: `read`, `write`, `owner`, `fullcontrol`. **For a read-only connector: `read`.**

Why it is better for least privilege:

- Default-deny. Consent alone confers zero data access, so a compromised app registration reaches nothing until a site owner opts in.
- **Two independent kill switches**: `DELETE /sites/{siteId}/permissions/{id}` (per-site), or revoke the Entra consent (global). Removing a list-level grant also kills access to all items in it regardless of item-level grants.
- Per-customer onboarding maps naturally: a site owner grants the connector `read` on their site; nothing else in the tenant is visible.
- Scope hierarchy is one-directional: `Sites.*` can be used to grant file-specific permissions, but a lower scope can never reach a higher-level resource.

Caveats:

- **Who can grant**: creating a *site*-level permission requires the caller to hold `Sites.FullControl.All`. List/item/file-level grants can be made with `Sites.Selected` + `FullControl`/`Owner`. So onboarding still needs a privileged actor (usually a one-time admin script or PnP PowerShell).
- **Inheritance breakage**: assigning permissions at list/item/file level **breaks permission inheritance** on that resource and counts against SharePoint's "unique security scopes per list or library" service limit (5,000). Site-collection-level grants do **not** break inheritance. For a sync connector, grant at **site level** and never at item level.
- Files vs listItems distinction: `ListItems.SelectedOperations.Selected` reaches all list items *and* files; `Files.SelectedOperations.Selected` reaches only files inside document libraries (mirrors `Files.Read.All` semantics, scoped to one file). The behavior depends on the target resource, **not** on whether you addressed it via `/drives/{id}/items/{id}` or `/sites/{id}/lists/{id}/items/{id}`.
- There is no `GET /sites` tenant enumeration under `Sites.Selected`. You must be told which sites to sync (store site IDs in your own config). This is a feature, not a bug, but it means discovery is out-of-band.

### 1.5 MSAL Python — token acquisition

`msal.ConfidentialClientApplication` with `acquire_token_for_client`. It maintains an internal app token cache keyed by scope and returns a cached token until ~5 min before expiry, so **call it before every request** rather than caching yourself.

```python
# (a) app-only token acquisition
import threading
import msal

class GraphAuth:
    """Thread-safe app-only token source. MSAL caches internally; call every request."""

    def __init__(self, tenant_id: str, client_id: str, *,
                 client_secret: str | None = None,
                 client_certificate: dict | None = None):
        # client_certificate = {"private_key": pem_str, "thumbprint": "ABC..."}  (preferred)
        self._lock = threading.Lock()
        self._app = msal.ConfidentialClientApplication(
            client_id=client_id,
            authority=f"https://login.microsoftonline.com/{tenant_id}",
            client_credential=client_secret or client_certificate,
            # Persist across process restarts only if you accept secret-at-rest risk:
            # token_cache=msal.SerializableTokenCache(),
        )
        self._scopes = ["https://graph.microsoft.com/.default"]

    def token(self) -> str:
        with self._lock:
            r = self._app.acquire_token_for_client(scopes=self._scopes)
        if "access_token" not in r:
            raise RuntimeError(
                f"auth failed: {r.get('error')}: {r.get('error_description')} "
                f"correlation_id={r.get('correlation_id')}"
            )
        return r["access_token"]
```

Gotchas:

- Scope list must be exactly `["https://graph.microsoft.com/.default"]`. Passing `["Files.Read.All"]` raises/fails in the client-credentials flow.
- `acquire_token_silent` is for user flows; for app-only, `acquire_token_for_client` *is* the silent path (it hits the cache first). Pass `force_refresh=True` only when reacting to an unexpected 401.
- MSAL's default token cache is in-memory and per-process. Fine for a daemon. If you run many short-lived workers, add a `SerializableTokenCache` on disk to avoid hammering the STS (which itself throttles).
- `AADSTS7000215` = wrong secret. `AADSTS700016` = wrong client_id/tenant. `AADSTS65001`/`Authorization_RequestDenied` on the Graph call = consent missing or (with `Sites.Selected`) no site grant.
- Sovereign clouds change the authority host and `scope` host (`graph.microsoft.us`, etc.).

**Sources §1**
- https://learn.microsoft.com/en-us/graph/auth-v2-service
- https://learn.microsoft.com/en-us/graph/permissions-selected-overview
- https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance
- https://learn.microsoft.com/en-us/graph/api/site-post-permissions

---

## 2. DRIVE MODEL — site → drive → driveItem

### 2.1 The hierarchy

```
site (SharePoint site / site collection or subsite)
 └── drives[]           = document libraries         (driveType: "documentLibrary")
      └── root          = driveItem with `root` facet
           └── children = driveItem[]  (folder facet | file facet | package facet)
 └── lists[]            = ALL lists, incl. document libraries as `list` resources
      └── items[]       = listItem[]   (a document-library listItem has .driveItem)

user
 └── drive              = the user's OneDrive (exactly one)  (driveType: "business" | "personal")
group (M365 group / Team)
 └── drive              = the group's default document library
```

`drive.driveType` is the discriminator, verbatim from the docs: "OneDrive personal drives return `personal`. OneDrive for Business returns `business`. SharePoint document libraries return `documentLibrary`."

### 2.2 Enumerating sites

| Goal | Call | App permission |
|---|---|---|
| All sites in tenant | `GET /sites` | `Sites.Read.All` |
| Root-level site collections (one per geo) | `GET /sites?$filter=siteCollection/root ne null&$select=siteCollection,webUrl` | `Sites.Read.All` |
| All sites across all geos | `GET /sites/getAllSites` | `Sites.Read.All` |
| Resolve by URL | `GET /sites/{hostname}:/sites/{path}` e.g. `/sites/contoso.sharepoint.com:/sites/marketing` | `Sites.Read.All` / `Sites.Selected` |
| Keyword search | `GET /sites?$search=...` | `Sites.Read.All` |

- Site ID format is a **composite triple**: `{hostname},{siteCollectionId-guid},{webId-guid}` e.g. `contoso.sharepoint.com,bf6fb551-...,65a04b8b-...`. All three parts are needed; a bare GUID will not resolve.
- `GET /sites` is **application-permission only** — delegated is "Not supported".
- `isPersonalSite` on the site object distinguishes OneDrive-backed personal sites from team sites. Handy filter for a connector that wants only SharePoint.
- Sites enumeration also supports delta (beta) and `/sites` webhooks for new-site discovery (per scan-guidance).

### 2.3 Enumerating document libraries in a site

```
GET /sites/{siteId}/drives                       # all document libraries
GET /sites/{siteId}/drive                        # the DEFAULT library only ("Documents"/"Shared Documents")
GET /sites/{siteId}/lists?$filter=list/template eq 'documentLibrary'
```

**Gotcha, verbatim from `drive-list`:** "Drives with the [system] facet are hidden by default. To list them, include `system` in your `$select` statement." So `GET /sites/{id}/drives` silently omits system libraries (Form Templates, Style Library, preservation holds, etc.). For a read-only sync you almost certainly want that default; be aware you *cannot* see them without asking.

Also: `GET /sites/{siteId}/drives` returns libraries of **that web only**, not subsites. Subsites must be enumerated separately (`GET /sites/{siteId}/sites`) and each has its own drives.

### 2.4 Enumerating items in a library

Three options, and they are not equivalent:

1. `GET /drives/{driveId}/root/delta` — **the only correct choice for a full crawl.** The docs are explicit: "If you are trying to maintain a full local representation of the items in a folder or a drive, you must use `delta` for the initial enumeration. Other approaches, such as paging through the `children` collection of a folder, are not guaranteed to return every single item if any writes take place during the enumeration."
2. `GET /drives/{driveId}/items/{itemId}/children` — recursive tree walk. Racy, more requests (2 resource units each vs 1 for delta-with-token), do not use for crawling.
3. `GET /sites/{siteId}/lists/{listId}/items?$expand=fields` — the lists path; needed only for custom column metadata (§8).

### 2.5 OneDrive personal vs OneDrive for Business vs SharePoint libraries

| | OneDrive personal (consumer MSA) | OneDrive for Business | SharePoint document library |
|---|---|---|---|
| `driveType` | `personal` | `business` | `documentLibrary` |
| Storage backend | consumer OneDrive | SharePoint (a personal site collection) | SharePoint |
| App-only client credentials | **Not available** — consumer MSA has no tenant/admin to consent app permissions | Yes | Yes |
| Drives per container | 1 | 1 per user | N per site |
| `listItem` relationship | No | Yes | Yes |
| `sha1Hash`/`crc32Hash` | Populated | Not populated | Not populated |
| `quickXorHash` | Populated | Populated | Populated |
| Prefer `deltashowsharingchanges`, security webhooks | Not supported | Supported | Supported |
| Delta `?token={timestamp}` | Not supported | Supported | Supported |
| `bundles` (albums) | Yes | No | No |
| `following` | No | Yes | — |

**Practical consequence:** a background daemon connector can only realistically target OneDrive for Business + SharePoint. Consumer OneDrive requires delegated auth per user. Treat "OneDrive personal" as out of scope unless you build a delegated flow.

For a tenant-wide OneDrive sweep you enumerate users (`GET /users?$select=id,userPrincipalName`) then `GET /users/{id}/drive`. Users without a OneDrive license have no default drive — expect `404` / `ResourceNotFound` and skip.

### 2.6 Addressing

```
/drives/{driveId}/items/{itemId}            # canonical, id-based — USE THIS
/drives/{driveId}/root:/path/to/file.docx   # path-based (colon syntax)
/drives/{driveId}/root:/folder:/children
/sites/{siteId}/drive/items/{itemId}        # equivalent for the default library
/shares/{encodedSharingUrl}/driveItem       # resolve a sharing URL
```

- **`driveItem.id` is only unique within its drive** ("The unique identifier of the item within the Drive"). Your connector's object identity must be the **pair** `(driveId, itemId)`, never `itemId` alone.
- Path-based addressing is convenient but breaks on rename/move and needs URL-encoding of every segment (`#`, `%`, `?`, `'`). Use id-based everywhere; derive paths only for display.
- `driveItem.sharepointIds` gives `listId`, `listItemId`, `listItemUniqueId`, `siteId`, `webId`, `siteUrl` — the bridge to the lists API and to SharePoint CSOM/REST. It is **not returned by default on `drive`**, and on driveItem you should `$select` it explicitly. Note that `$select=*,sharepointIds` is the pattern Microsoft's own scan-guidance example uses in the deltaLink.

**Sources §2**
- https://learn.microsoft.com/en-us/graph/api/resources/drive?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/drive-list?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/site-list?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/driveitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/onedrive-addressing-driveitems
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance

---

## 3. DELTA QUERY — `/drives/{driveId}/root/delta`

### 3.1 Endpoints

```
GET /drives/{driveId}/root/delta                       # whole drive, from scratch
GET /drives/{driveId}/root/delta?token=latest          # empty page + current deltaLink (skip initial crawl)
GET /drives/{driveId}/root/delta?token={deltaToken}    # changes since token
GET /drives/{driveId}/root/delta?token=2021-09-29T20%3A00%3A00Z   # SPO/ODB only
GET /drives/{driveId}/items/{itemId}/delta             # SCOPED to a subfolder
GET /sites/{siteId}/drive/root/delta
GET /users/{userId}/drive/root/delta
GET /groups/{groupId}/drive/root/delta
```

Supports `$select`, `$expand`, `$top`. App permission: least-privileged `Files.Read.All`; also satisfied by `Sites.Read.All`.

### 3.2 `@odata.nextLink` vs `@odata.deltaLink`

- **`@odata.nextLink`** — pagination *within the current change set*. Keep following it. Never persist it as your long-term cursor... except in one case: it *is* what you persist mid-crawl if you need to resume an interrupted initial crawl. It contains a token and is resumable.
- **`@odata.deltaLink`** — appears on the **last** page. This is your durable cursor. Persist the whole URL (or extract `token=`).
- Terminate the loop when you see a response with `@odata.deltaLink` (equivalently, no `@odata.nextLink`).
- Both links embed the token; do not reconstruct them by hand. Microsoft: "Clients should use the deltaLink provided by `delta` queries when possible, rather than generating their own token."

### 3.3 Token validity, `resyncRequired`, recovery

The v1.0 doc does not publish a TTL. What it does say:

> "There may be cases when the service can't provide a list of changes for a given token (for example, if a client tries to reuse an old token after being disconnected for a long time, or if server state has changed and a new token is required). In these cases the service returns an `HTTP 410 Gone` error with an error response containing one of the error codes below, and a `Location` header containing a new nextLink that starts a fresh delta enumeration from scratch."

Two documented error codes:

| Error code | Instruction |
|---|---|
| `resyncChangesApplyDifferences` | Replace local items with server's version (including deletes) if you're sure the service was up to date with your local changes at last sync. |
| `resyncChangesUploadDifferences` | Upload local items the service didn't return; upload files that differ. |

For a **read-only** connector both collapse to the same action: **discard the cursor, re-crawl from the `Location` nextLink, treat the result as a full snapshot, and reconcile deletions by set-difference against your local index.** This is exactly why your `ChangeBatch` needs `is_full_snapshot`.

Note the older `resyncRequired` code name still appears in the wild (and in the SharePoint/OneDrive direct APIs); handle **any 410 on a delta call** as resync, keyed off the status code rather than the string. Also handle `Location` header being present — it saves you a round trip.

Practically: treat cursors older than ~2–3 weeks as suspect and proactively resync; do not build a system that depends on a 6-month-old token working.

### 3.4 What delta covers

| Operation | Reported? | How it looks |
|---|---|---|
| Create | Yes | item with `file`/`folder` facet, new id |
| Content modify | Yes | same id, changed `cTag`, `eTag`, `size`, `file.hashes`, `lastModifiedDateTime` |
| Metadata-only modify | Yes | same id, changed `eTag`, **unchanged `cTag`** |
| **Rename** | Yes | same id, new `name`. Only the item itself — **descendants are NOT re-emitted** |
| **Move** (within drive) | Yes | same id, new `parentReference.id`. Descendants NOT re-emitted |
| **Delete** | Yes | same id + `deleted` facet |
| Move **between drives** | Partially — see §5 | looks like delete in source drive + create in destination drive |
| Permission change | Yes, but items appear with sharing info; use `Prefer: deltashowsharingchanges` to identify them |
| Restore from recycle bin | Yes | reappears as a change |

The delta feed is **recursive**: `root/delta` covers the entire hierarchy of the drive. `items/{itemId}/delta` covers that folder's entire subtree.

**Deleted item shape.** The `deleted` facet is minimal:

```json
{ "id": "2353010204ddgg", "name": "file5.txt", "deleted": { "state": "..." } }
```

`deleted` has exactly one property, `state` (String, "Represents the state of the deleted item"). Its presence (non-null) is the signal; docs: "the presence (non-null) of the resource value indicates that the file was deleted." Do **not** rely on `state` values — they are undocumented. Delta on OneDrive for Business omits `ctag` and `name` on delete rows; consumer OneDrive omits `ctag` and `size`. So a deletion row may be **id-only** — another reason to key your store on `(driveId, itemId)`.

Folder-deletion caveat from the docs: "you should only delete a folder locally if it is empty after syncing all the changes." Delta does not necessarily emit a `deleted` row for every descendant of a deleted folder.

### 3.5 Known limitations — the load-bearing ones

Quoted from the Remarks section:

1. **Latest state, not a change log.** "The delta feed shows the latest state for each item, not each change. If an item were renamed twice, it would only show up once, with its latest name." You cannot reconstruct history from delta.
2. **Duplicates are expected.** "The same item may appear more than once in a delta feed, for various reasons. You should use the last occurrence you see." → your batch processing must be idempotent and last-write-wins **within** a batch, in feed order.
3. **No path.** "The `parentReference` property on items won't include a value for **path**. This occurs because renaming a folder doesn't result in any descendants of the folder being returned from **delta**. **When using delta you should always track items by id**." → you must maintain your own parent-id → path materialization, and re-derive descendants' paths yourself when a folder is renamed/moved. This is the single biggest implementation cost of the delta model.
4. **Property omissions.** OneDrive for Business: `ctag` omitted on create/modify **and** on delete; `name` omitted on delete. Consumer OneDrive: `ctag`, `size` omitted on delete. So `cTag`-based change detection **does not work from the delta feed on OneDrive for Business / SharePoint** — you need `eTag` or `file.hashes` or a follow-up GET.
5. **Ordering.** No ordering guarantee is documented beyond "use the last occurrence". Parents are generally emitted before children in the initial crawl, but do not *rely* on it — buffer items whose parent you have not yet seen, or do a second pass.
6. **Parent items included.** Delta returns "items with direct changes to their content or metadata **and the parent hierarchy** of the changed items." So a changed leaf drags its ancestor folders into the feed. Use the `deltaExcludeParent` request header to suppress them: "If this request header is included, the response includes the items that have changed, and not the parent items in the hierarchy." Useful, but then you lose the free ancestor refresh.
7. **Scoping to a subfolder** works via `/drives/{id}/items/{folderId}/delta`. Caveat: the folder id must be stable and the folder must still exist; if the folder is deleted or moved out, the scoped delta breaks and you must resync. Whole-drive delta is more robust; prefer it unless the library is huge and you only care about one branch.

### 3.6 Useful `Prefer` headers

| Header | Effect |
|---|---|
| `Prefer: deltashowremovedasdeleted` | Report removals (including permission-loss removals) using the `deleted` facet rather than dropping them |
| `Prefer: deltatraversepermissiongaps` | Continue traversing into subtrees the app would otherwise be blocked from |
| `Prefer: deltashowsharingchanges` | Annotate items that appear *because of a permission change* with `@microsoft.graph.sharedChanged: "True"` |
| `Prefer: hierarchicalsharing` | Return sharing info only at permission-hierarchy roots + items with explicit sharing changes (big reduction in follow-up permission calls) |

Combine as one header: `Prefer: deltashowremovedasdeleted, deltatraversepermissiongaps, deltashowsharingchanges`. The docs state `deltashowsharingchanges` **requires** the other two, and that permission processing needs `Sites.FullControl.All`. Not supported on consumer OneDrive.

### 3.7 Cost

From the SharePoint throttling doc: "**Delta with a token** = 1 resource unit". Delta **without** a token (the initial crawl) is a multi-item query = **2 resource units**. Single-item GET = 1. Any permission operation, including `$expand=permissions` = **5**. This pricing is the strongest argument for delta over `children` enumeration and against blanket `$expand=permissions`.

### 3.8 Code — initial crawl and incremental loop

```python
# (c) initial delta crawl for one drive  +  (d) incremental loop with cursor persistence
import json, time, random, pathlib
import httpx

GRAPH = "https://graph.microsoft.com/v1.0"

# Only ask for what you need: fewer bytes, and $select is honored by delta.
DELTA_SELECT = ",".join([
    "id", "name", "eTag", "cTag", "size", "webUrl",
    "createdDateTime", "lastModifiedDateTime", "lastModifiedBy",
    "file", "folder", "package", "deleted", "root",
    "parentReference", "fileSystemInfo", "sharepointIds",
])

PREFER = "deltashowremovedasdeleted, deltatraversepermissiongaps"

class Throttled(Exception):
    def __init__(self, retry_after): self.retry_after = retry_after

class ResyncRequired(Exception):
    def __init__(self, location): self.location = location


class GraphClient:
    def __init__(self, auth: "GraphAuth", app_name="DocSync", version="1.0", company="Contoso"):
        self._auth = auth
        self._http = httpx.Client(
            timeout=httpx.Timeout(30.0, read=300.0),
            headers={
                # SharePoint prioritizes decorated traffic. NONISV for in-house apps.
                "User-Agent": f"NONISV|{company}|{app_name}/{version}",
            },
            follow_redirects=False,   # we handle /content 302 ourselves
        )

    def get(self, url: str, *, extra_headers: dict | None = None, max_attempts: int = 8) -> dict:
        for attempt in range(max_attempts):
            h = {"Authorization": f"Bearer {self._auth.token()}"}
            if extra_headers:
                h.update(extra_headers)
            r = self._http.get(url, headers=h)

            if r.status_code == 200:
                return r.json()

            if r.status_code in (429, 503, 504):
                # Retry-After is authoritative for SharePoint. Honor it exactly.
                ra = r.headers.get("Retry-After")
                delay = int(ra) if ra and ra.isdigit() else min(2 ** attempt, 300)
                time.sleep(delay + random.uniform(0, 1.0))   # jitter to de-sync workers
                continue

            if r.status_code == 410:
                # Delta token no longer usable -> full resync from Location.
                raise ResyncRequired(r.headers.get("Location"))

            if r.status_code == 401 and attempt == 0:
                continue  # token likely expired mid-flight; MSAL will mint a new one

            r.raise_for_status()
        raise RuntimeError(f"exhausted retries for {url}")


def delta_pages(client: GraphClient, start_url: str):
    """Yield (items, next_url_or_None, delta_link_or_None) page by page."""
    url = start_url
    while url:
        body = client.get(url, extra_headers={"Prefer": PREFER})
        items = body.get("value", [])
        nxt = body.get("@odata.nextLink")
        dl = body.get("@odata.deltaLink")
        yield items, nxt, dl
        url = nxt


def initial_crawl(client: GraphClient, drive_id: str, sink):
    """Full snapshot. Returns the deltaLink to persist as the cursor."""
    url = f"{GRAPH}/drives/{drive_id}/root/delta?$select={DELTA_SELECT}&$top=500"
    delta_link = None
    for items, nxt, dl in delta_pages(client, url):
        sink(items)
        # Checkpoint the nextLink too: an interrupted crawl can resume from here.
        if nxt:
            sink.checkpoint(nxt, is_final=False)
        if dl:
            delta_link = dl
    return delta_link


def incremental(client: GraphClient, drive_id: str, cursor_path: pathlib.Path, sink):
    state = json.loads(cursor_path.read_text()) if cursor_path.exists() else {}
    delta_link = state.get("delta_link")
    is_full_snapshot = False

    if not delta_link:
        delta_link = initial_crawl(client, drive_id, sink)
        is_full_snapshot = True
    else:
        try:
            new_link = None
            for items, nxt, dl in delta_pages(client, delta_link):
                sink(items)
                if dl:
                    new_link = dl
            delta_link = new_link or delta_link
        except ResyncRequired as e:
            sink.reset()                      # caller must treat what follows as authoritative
            start = e.location or f"{GRAPH}/drives/{drive_id}/root/delta?$select={DELTA_SELECT}"
            delta_link = initial_crawl(client, drive_id, sink)
            is_full_snapshot = True

    cursor_path.write_text(json.dumps({
        "drive_id": drive_id,
        "delta_link": delta_link,
        "updated_at": time.time(),
    }))
    return delta_link, is_full_snapshot
```

Cursor persistence rules learned the hard way:
- Persist the **full deltaLink URL**, not just the token — it encodes the `$select` you used. Changing `$select` between runs with the same token is not guaranteed to behave.
- Write the cursor **only after** the entire batch has been durably applied. If you crash mid-batch and the cursor advanced, you silently lose changes. Delta gives at-least-once semantics only if you commit atomically (batch + cursor in one transaction) or accept reprocessing.
- Store the cursor per `(driveId)`, plus the `$select` fingerprint and a `created_at`, so you can force resyncs when your schema changes.

**Sources §3**
- https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/deleted?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance
- https://learn.microsoft.com/en-us/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online

---

## 4. CHANGE NOTIFICATIONS — Graph subscriptions on drives

### 4.1 Supported resource paths (exact)

From the supported-resources table:

| Resource | Supported resource paths |
|---|---|
| `driveItem` on OneDrive **(personal)** | Changes to content within the hierarchy of *any folder*: `/users/{id}/drive/root` |
| `driveItem` on OneDrive **for work or school** | Changes to content within the hierarchy of the *root folder*: `/drives/{id}/root`, `/users/{id}/drive/root` |
| `list` under a SharePoint `site` | Changes to content within the *list*: `/sites/{site-id}/lists/{list-id}` |

Hard constraints:

- **Root only.** You cannot subscribe to an arbitrary folder in OneDrive for Business / SharePoint. The `driveItem.subscriptions` relationship says it plainly: "Only supported on the root of a drive." One subscription per drive.
- **`changeType` must be `updated`.** Verbatim: "Drive root item and list change notifications support only the `updated` changeType." There is no `created`/`deleted` for drives. Consequence: **the notification cannot tell you what kind of change happened.**
- Duplicate subscriptions (same `changeType` + `resource`) → `409 Conflict`.
- Alternative for SharePoint: subscribe to the **list** (`/sites/{siteId}/lists/{listId}`) instead of the drive. Same 30-day lifetime, also `updated`-only. Use the drive path — it lines up with `/drives/{id}/root/delta`.

### 4.2 Lifetime and renewal

- Max `expirationDateTime`: **42,300 minutes (under 30 days)** for OneDrive `driveItem` and SharePoint `list`.
- Anything under 45 minutes is auto-bumped to 45 minutes.
- Renew with `PATCH /subscriptions/{id}` and a new `expirationDateTime`. Renewal also refreshes the endpoint access token.
- **Renew well early** — renew at ~70–80% of lifetime (e.g. every 7 days for a 30-day sub) with retries; do not renew at T-1h.
- Add `lifecycleNotificationUrl` to receive `subscriptionRemoved`, `reauthorizationRequired`, and `missed` notifications. `missed` is the one that matters: it tells you Graph dropped notifications and you must go run delta.
- Latency for `driveItem`: **average < 1 minute, maximum 6 hours.** Plan for the 6-hour tail; this is why the periodic delta safety-net is mandatory.

### 4.3 Payload — "something changed", not "what changed"

The payload is a `changeNotificationCollection`:

```json
{ "value": [ {
  "id": "...",
  "subscriptionId": "{guid}",
  "subscriptionExpirationDateTime": "2026-09-15T22:11:09.952Z",
  "clientState": "secretClientValue",
  "changeType": "updated",
  "tenantId": "{guid}",
  "resource": "drives/{driveId}/root",
  "resourceData": { "@odata.type": "#Microsoft.Graph.DriveItem", "@odata.id": "...", "id": "..." }
} ] }
```

**For drives, `resource` points at the drive root — not at the item that changed.** This is the key architectural fact. `includeResourceData` / rich notifications are not supported for driveItem. So the notification is a pure **doorbell**: "something in this drive changed, come look."

Therefore the standard pattern (which the scan-guidance doc prescribes) is:

```
Discover sites/drives → Crawl (delta, no token) → Subscribe (/drives/{id}/root, updated)
   → run delta with your stored token IMMEDIATELY after subscribing (closes the gap between
     crawl and subscription)
   → on each notification: verify clientState, enqueue, return 202 fast, then run delta
   → coalesce: debounce notifications per drive; on a hot drive, run delta on a timer
     (e.g. every 5 min) rather than per notification
   → periodic safety-net delta regardless of notifications, "no more than once per day"
```

Microsoft's own wording: "We recommend using delta query with your last change token immediately after you subscribe to webhooks to ensure that you don't miss any changes that happened between initial crawl and setting up your webhooks." And: "Even with webhooks sending your application notifications, you may want to provide a periodic delta query to ensure that no changes are missed... We recommend no more than once per day for this periodic check."

### 4.4 Validation handshake

On `POST /subscriptions`, Graph immediately POSTs to your `notificationUrl`:

```
POST https://{notificationUrl}?validationToken={opaqueToken}
Content-Type: text/plain; charset=utf-8
```

You must respond **within 10 seconds** with:
- `HTTP 200 OK`
- `Content-Type: text/plain`
- body = the **URL-decoded, plain-text** validation token

"The validation token must be returned in plain text. If the client returns an encoded validation token, the validation fails." If validation fails, the subscription is not created. `lifecycleNotificationUrl` is validated the same way.

### 4.5 Notification-endpoint SLOs (these will bite you)

- **3 seconds** to return 2xx or the notification is considered failed. Retries get a 10-second budget, with exponential backoff, for **up to 4 hours**.
- Endpoint marked **"slow"** if >10% of responses exceed 3s in a 10-minute window → new notifications delayed 10 minutes.
- Endpoint marked **"drop"** if >15% exceed the 10s retry timeout in a 10-minute window → **notifications dropped for 10 minutes and are unrecoverable.**
- So: your handler must do nothing but `clientState` check → enqueue → `202 Accepted`. Never call Graph inside the handler.
- `clientState` (max 128 chars) is **required in practice** — it is your only authenticity check on an unauthenticated public endpoint. Compare it; reject mismatches.
- If you cannot meet 3s reliably, use **Azure Event Hubs** or **Event Grid** delivery instead of webhooks.
- Endpoint must be public HTTPS with TLS 1.2+. You can firewall to Microsoft 365 published IP ranges.

### 4.6 Minimal receiver

```python
# FastAPI notification receiver. Does the minimum, fast.
from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
import hmac, os

app = FastAPI()
CLIENT_STATE = os.environ["GRAPH_CLIENT_STATE"]

@app.post("/graph/notify")
async def notify(request: Request, validationToken: str | None = None):
    # 1. Validation handshake: echo the token as plain text, HTTP 200, within 10s.
    if validationToken is not None:
        return PlainTextResponse(validationToken, status_code=200,
                                 media_type="text/plain; charset=utf-8")

    body = await request.json()
    drives = set()
    for n in body.get("value", []):
        if not hmac.compare_digest(n.get("clientState", ""), CLIENT_STATE):
            continue                      # forged / stale subscription: ignore silently
        res = n.get("resource", "")       # "drives/{driveId}/root"
        if res.startswith("drives/"):
            drives.add(res.split("/")[1])

    # 2. Enqueue only. NEVER call Graph here -- 3-second budget.
    for drive_id in drives:
        await QUEUE.put({"drive_id": drive_id})

    return Response(status_code=202)      # 202 Accepted
```

**Sources §4**
- https://learn.microsoft.com/en-us/graph/change-notifications-overview
- https://learn.microsoft.com/en-us/graph/change-notifications-delivery-webhooks
- https://learn.microsoft.com/en-us/graph/api/resources/subscription?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/change-notifications-lifecycle-events
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance

---

## 5. IDENTITY — is `driveItem.id` stable?

### 5.1 `driveItem.id`

Docs: "**id** | String | The unique identifier of the item **within the Drive**. Read-only."

| Operation | `id` stable? | Basis |
|---|---|---|
| Rename | **Yes** | Delta remarks: renaming shows the same item "with its latest name"; docs instruct "always track items by id" |
| Move within the same drive | **Yes** | Same — `parentReference.id` changes, `id` does not |
| Content edit / new version | **Yes** | Versions are children of the item |
| Delete → restore from recycle bin | Generally yes for restore-in-place; **do not rely on it** |
| **Move between drives / libraries** | **NO** | ids are scoped to a drive; the item gets a new id in the destination drive |
| Copy | **No** (new item) | — |
| Site/library migration, tenant-to-tenant move | **No** | — |

**The critical non-clean mapping:** cross-drive moves surface as `deleted` in the source drive's delta and `created` in the destination drive's delta, with **no correlation identifier linking them**. A connector will see delete+create, i.e. it looks like data loss followed by new data. If cross-library moves matter to you, you must correlate heuristically on `file.hashes.quickXorHash` + `size` + `name` + `createdDateTime` within a time window. There is no supported way to do it exactly.

### 5.2 `eTag` vs `cTag` — exactly what changes each

Verbatim from the driveItem resource:

- **`eTag`**: "eTag for the entire item (**metadata + content**). Read-only."
- **`cTag`**: "An eTag for the **content** of the item. This eTag isn't changed if only the metadata is changed. **Note** This property isn't returned if the item is a folder. Read-only."

And on folders specifically:

> "The eTag and cTag properties work differently on containers (folders). The **cTag** value is modified when content or metadata of **any descendant** of the folder is changed. The **eTag** value is only modified when the folder's own properties are changed, except for properties that are derived from descendants (like **childCount** or **lastModifiedDateTime**)."

Decision table:

| Question | Use |
|---|---|
| Did anything about this file change (rename, metadata, content)? | `eTag` |
| Did the **bytes** change (do I need to re-download)? | `cTag` |
| Did anything in this folder's subtree change? | folder's `cTag` |
| Did this folder itself get renamed/re-permissioned? | folder's `eTag` |

**Two traps:**
1. `cTag` **is not returned for folders in OneDrive for Business / SharePoint document libraries** ("In OneDrive for Business or SharePoint document libraries, the cTag property isn't returned, if the driveItem has a folder facet"). So the folder-subtree-cTag trick works on consumer OneDrive only.
2. **Delta omits `cTag` on OneDrive for Business** for create/modify *and* delete. So the "use cTag to decide whether to re-download" advice from the scan-guidance doc **cannot be followed directly from the delta feed** on ODB/SPO. You must either use `eTag`, or use `file.hashes.quickXorHash` (which delta *does* return if you `$select` it), or do a per-item `GET` (1 resource unit each — expensive at scale).

Recommendation: **use `file.hashes.quickXorHash` as your content-change key and `eTag` as your any-change key.** Both come back in the delta feed with `$select`. Fall back to `size` + `lastModifiedDateTime` only when hashes are absent.

eTag format note: SharePoint eTags look like `"{GUID},N"` where N is the version counter, and are quoted. Treat them as opaque strings; do not parse. They are also not comparable across drives.

### 5.3 Other durable identifiers

| Identifier | Where | Durability | Notes |
|---|---|---|---|
| `(driveId, driveItem.id)` | driveItem | Stable within a drive across rename/move | **Use this as your primary key** |
| `sharepointIds.listItemUniqueId` | driveItem, listItem | A GUID; stable for the item within the site; **survives moves between libraries in the same site** in practice | Not contractually documented as such — the docs only say "identifiers useful for SharePoint REST compatibility". Verify against your tenant before depending on it. |
| `sharepointIds.listItemId` | driveItem, listItem | Integer, unique **within a list only**; reused after deletion | Do not use as an identity |
| `listItem.id` | listItem | Same integer as `listItemId` | Note: `listItem.id` ≠ `driveItem.id` — they are different id spaces for the same object |
| `webUrl` | driveItem | Changes on rename/move | Display only |
| `eTag` GUID prefix | driveItem | The GUID portion is the listItemUniqueId | Undocumented; don't parse |

Composite key recommendation for the connector:

```python
stable_object_id = f"{drive_id}:{item_id}"
# and record, for reconciliation only:
#   sharepoint_unique_id = sharepointIds.listItemUniqueId
#   site_id, list_id     = sharepointIds.siteId, sharepointIds.listId
```

**Sources §5**
- https://learn.microsoft.com/en-us/graph/api/resources/driveitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/sharepointids?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/listitem?view=graph-rest-1.0

---

## 6. HASHES — the `file.hashes` facet

### 6.1 What exists

```json
"file": {
  "mimeType": "application/pdf",
  "hashes": {
    "crc32Hash":     "string (hex)",
    "sha1Hash":      "string (hex)",
    "sha256Hash":    "string (hex)",
    "quickXorHash":  "string (base64)"
  }
}
```

Verbatim from the `hashes` resource:

- `crc32Hash` — "The CRC32 value of the file (if available). Read-only."
- `quickXorHash` — "A proprietary hash of the file that can be used to determine if the contents of the file change (if available). Read-only."
- `sha1Hash` — "SHA1 hash for the contents of the file (if available). Read-only."
- **`sha256Hash` — "This property isn't supported. Don't use."**
- Preamble: "Not all services provide a value for all hash properties listed."
- **Key note:** "**quickXorHash** is the only value that is guaranteed to be available for both OneDrive for work or school and OneDrive for home."

### 6.2 Population by service

| | OneDrive personal | OneDrive for Business | SharePoint Online library |
|---|---|---|---|
| `quickXorHash` | ✅ | ✅ | ✅ |
| `sha1Hash` | ✅ | ❌ | ❌ |
| `crc32Hash` | ✅ | ❌ | ❌ |
| `sha256Hash` | ❌ (documented as unsupported everywhere) | ❌ | ❌ |

For a SharePoint Online + OneDrive for Business connector: **`quickXorHash` is the only hash you get. Plan on it and nothing else.** Do not design a content-addressed store expecting SHA-256 from Graph; if you need SHA-256 you must download and compute it yourself.

The `hashes` object may be **absent entirely** for some items — very large files mid-upload, malware-quarantined items, OneNote packages, some `.aspx` pages, and items whose processing hasn't completed (`pendingOperations` facet present). Always handle `file.hashes` missing or `quickXorHash` missing.

### 6.3 Is `quickXorHash` documented and reimplementable in Python?

**Yes.** Microsoft publishes both a prose algorithm spec and a C# reference implementation at `/onedrive/developer/code-snippets/quickxorhash`. Pseudocode from the doc:

```
block = 20-byte array
XorHash0(rgb):  ret = zero(); for i in 0..len: ret ^= rotate(extend8(rgb[i]), i * 11); return reverse(ret)
XorHash(rgb):   return xor(extend64(rgb.Length), XorHash0(rgb))
```

Constants from the reference implementation: `WidthInBits = 160`, `Shift = 11`, `BitsInLastCell = 32`, state = 3 × UInt64 (`(160-1)/64 + 1`). Final step XORs the little-endian 8-byte file length into the least-significant bytes; output is 20 bytes, base64-encoded (which is why `quickXorHash` is base64 while the others are hex).

Streaming Python implementation (matches the reference; process in `WidthInBits`-aligned chunks):

```python
import base64, struct

class QuickXorHash:
    _WIDTH_IN_BITS = 160
    _SHIFT = 11
    _BITS_IN_LAST_CELL = 32
    _CELLS = (_WIDTH_IN_BITS - 1) // 64 + 1          # 3

    def __init__(self):
        self._data = [0] * self._CELLS
        self._length = 0
        self._shift = 0

    def update(self, buf: bytes) -> None:
        n = len(buf)
        if n == 0:
            return
        cur = self._shift
        vec_i = cur // 64
        vec_off = cur % 64
        for i in range(min(n, self._WIDTH_IN_BITS)):
            is_last = (vec_i == self._CELLS - 1)
            bits = self._BITS_IN_LAST_CELL if is_last else 64
            if vec_off <= bits - 8:
                acc = 0
                for j in range(i, n, self._WIDTH_IN_BITS):
                    acc ^= buf[j]
                self._data[vec_i] ^= (acc << vec_off) & 0xFFFFFFFFFFFFFFFF
            else:
                i1 = vec_i
                i2 = 0 if is_last else vec_i + 1
                low = bits - vec_off
                acc = 0
                for j in range(i, n, self._WIDTH_IN_BITS):
                    acc ^= buf[j]
                self._data[i1] ^= (acc << vec_off) & 0xFFFFFFFFFFFFFFFF
                self._data[i2] ^= acc >> low
            vec_off += self._SHIFT
            while vec_off >= bits:
                vec_i = 0 if is_last else vec_i + 1
                vec_off -= bits
                is_last = (vec_i == self._CELLS - 1)
                bits = self._BITS_IN_LAST_CELL if is_last else 64
        self._shift = (self._shift + self._SHIFT * (n % self._WIDTH_IN_BITS)) % self._WIDTH_IN_BITS
        self._length += n

    def digest(self) -> bytes:
        out = bytearray((self._WIDTH_IN_BITS - 1) // 8 + 1)     # 20 bytes
        for i in range(self._CELLS - 1):
            out[i * 8:(i + 1) * 8] = struct.pack("<Q", self._data[i])
        tail = struct.pack("<Q", self._data[-1])
        start = (self._CELLS - 1) * 8
        out[start:] = tail[: len(out) - start]
        length_bytes = struct.pack("<q", self._length)
        base = self._WIDTH_IN_BITS // 8 - len(length_bytes)      # 20 - 8 = 12
        for i, b in enumerate(length_bytes):
            out[base + i] ^= b
        return bytes(out)

    def b64(self) -> str:
        return base64.b64encode(self.digest()).decode("ascii")


# Verify against a known file before trusting it in production:
#   h = QuickXorHash()
#   for chunk in iter(lambda: f.read(64 * 1024 * 5), b""):   # multiple of 160 is safest
#       h.update(chunk)
#   assert h.b64() == item["file"]["hashes"]["quickXorHash"]
```

Caveats: the streaming path is sensitive to chunk boundaries relative to `WIDTH_IN_BITS = 160`. Feed chunks that are **multiples of 160 bytes** (except the last) to stay exactly aligned with the reference implementation's shift bookkeeping, and always validate against a real Graph-reported hash in CI. Well-tested third-party packages exist (`quickxorhash` on PyPI) — prefer one of those over hand-rolling unless you have a reason not to.

### 6.4 Can you get a hash without downloading?

**Yes.** `file.hashes` is item metadata:

```
GET /drives/{driveId}/items/{itemId}?$select=id,name,size,file
GET /drives/{driveId}/root/delta?$select=id,name,size,file,deleted,parentReference
```

The hash comes back in the delta feed itself for free. This is the single most valuable property for a sync connector: it lets you answer "do I need to fetch the bytes?" for an entire library in one delta pass, at 1 resource unit per page. **Design the connector around `quickXorHash` from delta.**

Caveats: absent hashes (see 6.2), and the hash is of the **stored** stream, so for Office files edited in-browser it changes on autosave even when semantic content is unchanged.

**Sources §6**
- https://learn.microsoft.com/en-us/graph/api/resources/hashes?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/file?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/onedrive/developer/code-snippets/quickxorhash

---

## 7. CONTENT DOWNLOAD

### 7.1 Two routes

```
GET /drives/{driveId}/items/{itemId}/content
  -> HTTP 302 Found
     Location: https://<tenant>-my.sharepoint.com/... (or *.files.1drv.com)
```

or fetch the URL directly from metadata:

```
GET /drives/{driveId}/items/{itemId}?$select=id,@microsoft.graph.downloadUrl
```

Verbatim: "Returns a `302 Found` response redirecting to a preauthenticated download URL for the file, which is the same URL available through the `@microsoft.graph.downloadUrl` property."

### 7.2 Pre-authenticated URL lifetime — the docs contradict themselves

- `driveItem` resource: "The `@microsoft.graph.downloadUrl` value is a short-lived URL and can't be cached. The URL is invalidated after for a short period of time (**1 hour**). Removing file permissions for a user might not immediately invalidate the URL."
- `driveItem-get-content`: "Preauthenticated download URLs are valid for a limited time. Use them **immediately, as they might expire within minutes.**"

**Treat it as "minutes".** Rules:
- Never persist a `downloadUrl`. Never put one in a queue message that might sit.
- Do **not** send an `Authorization` header to the download URL — the host is not Graph and an unexpected Authorization header can cause failures. "You don't need to include an `Authorization` header when you access the download URL."
- Do **not** blindly `follow_redirects=True` on your authenticated Graph client — httpx/requests will forward the `Authorization` header cross-host in some configurations. Handle the 302 explicitly with a separate unauthenticated client.
- Security note worth writing down: the URL is a bearer credential in a query string. Do not log it. "Removing file permissions for a user might not immediately invalidate the URL" — it's a capability URL with no revocation guarantee.

### 7.3 Conditional and partial fetches

- `If-None-Match: {eTag or cTag}` on `/content` → `304 Not Modified`. Verbatim: "If this request header is included and the eTag (or cTag) provided matches the current tag on the file, an `HTTP 304 Not Modified` response is returned." Free bandwidth saving; use it.
- `Range: bytes=0-1023` → `206 Partial Content` with `Content-Range`. **Critical placement rule:** "You must append the `Range` header to the actual `@microsoft.graph.downloadUrl` URL and **not** to the request for `/content`." If the range can't be served you get a `200` with the whole file — check the status code, don't assume 206.

### 7.4 Large files

There is no documented max download size, but:
- **Stream to disk.** Never `response.content` a multi-GB file.
- Egress throttling: **400 GB/hour per app per tenant** and 100 GB/hour per user. A large initial crawl of a big tenant will hit egress before it hits request limits. Budget it.
- Resumable download = re-`GET` the item metadata to mint a **fresh** `downloadUrl`, then `Range: bytes={offset}-`. The old URL will be dead.
- Downloading a driveItem costs **1 resource unit** per the SharePoint cost table (cheap in RU terms; expensive in egress).
- Set a generous read timeout but a tight connect timeout.
- Items with the `malware` facet will fail to download. Items with `pendingOperations` may return incomplete content or 404 — retry later.
- Format conversion: `GET /items/{id}/content?format=pdf` exists (`driveitem-get-content-format`) and is genuinely useful for indexing Office docs, but it's a conversion service with its own limits and does not work for every source type.

```python
# Content download: explicit 302 handling, no auth header on the CDN host, streamed.
def download(client: GraphClient, drive_id: str, item_id: str, dest: str,
             known_ctag: str | None = None) -> bool:
    """Returns True if bytes were written, False if 304 Not Modified."""
    url = f"{GRAPH}/drives/{drive_id}/items/{item_id}/content"
    headers = {"Authorization": f"Bearer {client._auth.token()}"}
    if known_ctag:
        headers["If-None-Match"] = known_ctag

    r = client._http.get(url, headers=headers)      # follow_redirects=False
    if r.status_code == 304:
        return False
    if r.status_code not in (301, 302, 303, 307, 308):
        r.raise_for_status()
    location = r.headers["Location"]                 # pre-authenticated, short-lived

    # Separate client: NO Authorization header, NO logging of `location`.
    with httpx.stream("GET", location, timeout=httpx.Timeout(30.0, read=600.0)) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in resp.iter_bytes(1024 * 1024):
                fh.write(chunk)
    return True
```

**Sources §7**
- https://learn.microsoft.com/en-us/graph/api/driveitem-get-content?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/driveitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/driveitem-get-content-format?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online

---

## 8. SHAREPOINT COMPLICATIONS

### 8.1 driveItem vs listItem — the dual identity

Verbatim: "Items in SharePoint document libraries can be represented as `listItem` **or** `driveItem` resources." And from the listItem side: "All items in a SharePoint document library can be represented as a `listItem` or `driveItem` resource. Column values in the list are available through the `fieldValueSet` dictionary."

Two views of one object, with **different ids and different capabilities**:

| Capability | drive API (`driveItem`) | lists API (`listItem`) |
|---|---|---|
| id | `driveItem.id` (opaque string, unique per drive) | `listItem.id` (integer string, unique per list) |
| Content bytes / `/content` / `downloadUrl` | ✅ | Only via `listItem.driveItem` |
| `file.hashes`, `size`, `cTag` | ✅ | ❌ |
| Custom columns / metadata | ❌ | ✅ via `$expand=fields` |
| Content type | ❌ | ✅ `contentType` (`contentTypeInfo`) |
| Delta | ✅ `/drives/{id}/root/delta` | ✅ `/sites/{s}/lists/{l}/items/delta` |
| Folder hierarchy | ✅ natural | Awkward (folders are list items too) |
| Non-document lists (Tasks, Issues, custom lists) | ❌ invisible | ✅ |
| Permissions | ✅ `/permissions` | ✅ `/permissions` |
| Versions | ✅ `driveItemVersion` | ✅ `listItemVersion`, `documentSetVersion` |

Crossing between them:

```
GET /drives/{driveId}/items/{itemId}?$expand=listItem($expand=fields)
GET /sites/{siteId}/lists/{listId}/items/{listItemId}/driveItem
GET /drives/{driveId}/items/{itemId}?$select=sharepointIds     # -> listId, listItemId, listItemUniqueId
```

**The `$expand=listItem($expand=fields)` trick works on `delta` too** (delta supports `$expand`). This is the cleanest way to get custom metadata in a single crawl. But it is expensive and can blow up page sizes; benchmark it, and consider a second pass over only changed items instead.

### 8.2 Custom columns / metadata

- Live in `listItem.fields`, a `fieldValueSet` — an open dictionary keyed by **internal** column names (`Title`, `Modified`, `MyCustomField`, `MyCustomFieldx0020Two` — spaces become `_x0020_`).
- Column definitions: `GET /sites/{siteId}/lists/{listId}/columns` → `columnDefinition[]` (gives `name`, `displayName`, `columnGroup`, type facets, `indexed`, `required`, `hidden`).
- Lookup and Person/Group columns come back as `{FieldName}LookupId` / `{FieldName}Id` plus a display string. Taxonomy (managed metadata) columns are notoriously awkward via Graph — expect `{ "Label": ..., "TermGuid": ..., "WssId": ... }` shapes and consider them semi-structured.
- `fields` are **not** returned by default anywhere; you must `$expand=fields` (optionally `$select` within it: `$expand=fields($select=Title,Department)`).
- **Mapping gap:** there is no way to get custom columns from the drive API alone. If your connector's `get_metadata(id)` must include SharePoint columns, it is a **two-API-call operation**, or a `$expand` on delta.

### 8.3 Content types

`listItem.contentType` is a `contentTypeInfo` (`id`, `name`). Full content-type definitions are at `GET /sites/{siteId}/contentTypes` and `GET /sites/{siteId}/lists/{listId}/contentTypes`. **Completely invisible via the drive API.** If your connector classifies documents by content type, you need the lists API.

### 8.4 Versioning

- `GET /drives/{driveId}/items/{itemId}/versions` → `driveItemVersion[]` (`id` like `"3.0"`, `lastModifiedDateTime`, `size`, `publication`).
- `GET /drives/{driveId}/items/{itemId}/versions/{versionId}/content` downloads a specific version.
- Delta reports only the **current** state. Version creation shows as a modify. You cannot enumerate "new versions since X" from delta — you must GET the versions collection per item.
- **Major/minor versioning:** `publication` (a `publicationFacet`) carries `level` (`published`/`checkout`) and `versionId`. It is **not returned by default** — `$select=publication` explicitly. For a read-only connector on a library with minor versions and content approval enabled, this determines whether you're indexing a draft nobody can see.

### 8.5 Check-out state

- `publication.level == "checkout"` indicates a checked-out item.
- The drive API exposes `checkout`/`checkin`/`discardCheckout` actions, so state is inferable, but there is **no first-class `checkedOutBy` property on driveItem in v1.0**. To get "who has it checked out" you need the listItem `fields` (`CheckoutUser` / `CheckoutUserLookupId`) or SharePoint REST.
- Behavioral trap: with **required check-out** enabled on a library, a checked-out-never-checked-in file may be **invisible or content-inaccessible** to an app-only caller. Some libraries with "require documents to be approved" will hide unapproved drafts from a reader-role principal. Your crawl will simply not see those files. This is a silent-incompleteness failure mode; note it in your connector docs.

### 8.6 OneNote notebooks

- A OneNote notebook surfaces as a driveItem with a **`package` facet** (`package.type == "oneNote"`), not a folder and not a file. The docs: "The `package` resource indicates that a driveItem is the top-level item in a 'package'... An example of a package is a OneNote notebook."
- Packages are "treated like files in some contexts and folders in others." A notebook has **no meaningful `/content`** — you cannot download it as a document. It also generally has no useful `file.hashes`.
- The real content is behind the separate **OneNote API** (`/sites/{id}/onenote/notebooks|sections|pages`, page HTML via `/pages/{id}/content`), which needs `Notes.Read.All` — a *different* permission your connector probably didn't ask for.
- **Connector rule: detect `package` and skip it, or route to a dedicated OneNote handler.** Do not attempt `/content`. Also expect the notebook's internal `.one` section files to appear as ordinary driveItems inside it if you traverse naively — indexing those yields binary garbage.

### 8.7 `.aspx` site pages

- Modern site pages live in the **"Site Pages"** library, which *is* a document library and *does* appear in `GET /sites/{id}/drives`, so `.aspx` files show up in your drive delta as ordinary files.
- `GET /content` on an `.aspx` returns the raw ASPX/page-XML markup, not rendered HTML. It contains web-part JSON blobs and is close to useless as indexable text.
- The proper API is `GET /sites/{siteId}/pages` (`sitePage` / `baseSitePage`, with `canvasLayout`, `webParts`, `titleArea`) — v1.0 for `sitePage`, richer in beta. Requires `Sites.Read.All`.
- **Connector rule:** either exclude the Site Pages library by name/template, or special-case `.aspx` to the pages API. Filter with `GET /sites/{id}/lists?$filter=list/template eq 'documentLibrary'` and drop `sitePages` template libraries, or match on `list.template == "sitePages"`.

### 8.8 What needs the lists API (summary)

| Need | drive API | lists API |
|---|---|---|
| Files, folders, bytes, hashes, size | ✅ | — |
| Change feed for a library | ✅ (`root/delta`) | ✅ (`items/delta`) |
| Custom columns / managed metadata | ❌ | ✅ |
| Content types | ❌ | ✅ |
| Column schema | ❌ | ✅ (`/columns`) |
| Non-document lists | ❌ | ✅ |
| Check-out user | ❌ (only `publication.level`) | ✅ (`fields.CheckoutUser`) |
| Site pages structured content | ❌ | `/sites/{id}/pages` (third API) |
| OneNote content | ❌ | `/sites/{id}/onenote/...` (fourth API) |

### 8.9 Recycle bin behavior on delete

- SharePoint/OneDrive deletes are **soft**. `DELETE /drives/{d}/items/{i}` moves the item to the site's first-stage recycle bin (default 93 days), then second-stage (site collection) recycle bin.
- Delta reports the delete via the `deleted` facet at soft-delete time — so from a connector's perspective, a soft delete is a delete. Good.
- **Restore** from the recycle bin reappears in delta as a change (create/modify). Usually the same `id`. Your connector should treat un-deletion as a normal upsert, not as an error.
- v1.0 has `POST /drives/{d}/items/{i}/restore` (restore a deleted driveItem currently in the recycle bin) and `POST .../permanentDelete`. The **`recycleBin` / `recycleBinItem` resources for enumerating the bin are beta-only** (`GET /sites/{siteId}/recycleBin/items`) — do not build on them for production.
- Consequence for read-only sync: you **cannot** distinguish "soft-deleted, recoverable" from "permanently gone" from the delta feed alone. If that distinction matters (e.g. for a legal-hold or backup product), you need the beta recycle-bin API, and you should mark deletions as tentative for the retention window rather than hard-purging your index.
- **Retention/preservation hold**: items under retention policy get copied to a hidden "Preservation Hold Library" (a `system`-faceted library, hidden from `/drives` by default). A "deleted" item may still physically exist there. Your connector won't see it, which is usually correct.

**Sources §8**
- https://learn.microsoft.com/en-us/graph/api/resources/listitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/driveitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/fieldvalueset?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/columndefinition?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/contenttypeinfo?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/package?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/publicationfacet?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/driveitemversion?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/sitepage?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/recyclebin?view=graph-rest-beta
- https://learn.microsoft.com/en-us/graph/api/driveitem-restore?view=graph-rest-1.0

---

## 9. RATE LIMITS + THROTTLING

### 9.1 The two throttling layers

Graph is a front door; SharePoint is the backend. **Both** throttle, with different models.

**Graph-level** (`/graph/throttling`, `/graph/throttling-limits`):
- `429 Too Many Requests` with `Retry-After` (seconds).
- Global cap across all services: **130,000 requests per 10 seconds per app across all tenants.**
- Error body: `{"error":{"code":"TooManyRequests", ...}}`.

**SharePoint-level** (`/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online`) — this is the one you will actually hit. It is measured in **resource units**, not requests.

Resource unit cost per Graph request:

| RU | Operations |
|---|---|
| **1** | Single-item query (get item); **delta with a token**; download file from drive item |
| **2** | Multi-item query (list children, **delta without a token**); create/update/delete/upload |
| **5** | **All permission resource operations, including `$expand=permissions`** |

Per-app-per-tenant limits (scale with tenant license count):

| Window | 0–1k licenses | 1k–5k | 5k–15k | 15k–50k | 50k+ |
|---|---|---|---|---|---|
| **1 min** | 1,250 RU | 2,500 | 3,750 | 5,000 | 6,250 |
| **24 h** | 1,200,000 RU | 2,400,000 | 3,600,000 | 4,800,000 | 6,000,000 |

Plus: **Ingress 400 GB/h**, **Egress 400 GB/h** per app per tenant (no license scaling). Tenant-wide resource units: 18,750–93,750 per 5 min. Per user: 3,000 requests / 5 min, 100 GB egress/hour.

Microsoft's own rule of thumb: "you can estimate the request rate using an average of 2 resource units per request, and divide resource unit limits by 2 to get the estimated request rate."

### 9.2 Concrete budget for a large initial crawl

Take a 5,000-seat tenant: **2,500 RU/min, 2,400,000 RU/24h.**

- Initial delta (no token) = 2 RU per page. At `$top=500`, that's 2 RU per 500 items → **~1,000 items per RU-pair**, i.e. 2,400,000 RU/day ÷ 2 × 500 = **600 million items/day** in theory on delta alone. Delta enumeration is essentially never the bottleneck.
- Content download = 1 RU each **but** counts against 400 GB/h egress. Averaging 500 KB/file, egress caps you at ~800,000 files/hour. Averaging 5 MB/file: ~80,000 files/hour.
- `$expand=permissions` at **5 RU** is the killer: 2,500 RU/min ÷ 5 = **500 permission calls/minute**, i.e. 720,000/day. Crawling permissions for 10M items is a ~14-day job. This is why `Prefer: hierarchicalsharing` exists and why you should not fetch per-item permissions by default.

**So: the initial crawl bottleneck is (a) egress for content and (b) permissions. Not metadata.**

### 9.3 What to do

Mandatory:
1. **Honor `Retry-After` exactly.** "Throttled requests count towards usage limits, so failure to honor `Retry-After` may result in more throttling." Aggressive retries make it worse.
2. **Pause globally on 429/503**, not just the failing worker. Scan guidance: "you should ensure that you pause all further requests... This is especially important in multi-threaded scenarios."
3. **Handle 503 the same as 429.** 429 = you sent too many; 503 = service busy. Both carry `Retry-After`. Persistent 503 with no recovery = you have been **blocked** (app-level block, notified via the Message Center) — stop and fix.
4. **Decorate the User-Agent.** "Well-decorated traffic will be prioritized over traffic that isn't properly decorated." Exact formats:
   - ISV: `ISV|CompanyName|AppName/Version`
   - In-house/enterprise: `NONISV|CompanyName|AppName/Version`
   Pipe separators between the first three, slash before version, per RFC2616. Also register and use a real AppID/AppTitle.
5. **Do NOT rely on `RateLimit-*` headers.** Verbatim: "SharePoint Online **does not return or support** `IETF RateLimit` headers... applications should not depend on them for SharePoint Online and should instead honor the `Retry-After` header." (The general Graph throttling page says to use them where available — SharePoint is an explicit exception. Don't write code that requires them.)
6. **Do not create multiple AppIDs to dodge limits.** Explicitly called out as an anti-pattern: "Applications running against the same tenant ultimately share the same resource bucket... ended up exhausting the tenant's resource."

Strong recommendations:
7. **Delta with a token everywhere.** Microsoft *discounts* it to 1 RU specifically to reward the pattern.
8. **Schedule big crawls off-peak.** "Throttling and/or performance slowdowns have a higher tendency to occur during peak hours... Off peak hours are typically nights and weekends in your region's time zone."
9. **Concurrency**: bound it per tenant (start at 4–8 in-flight requests per tenant, adaptive), not per drive. Add jitter so parallel workers don't resonate.
10. **Exponential backoff with jitter** when no `Retry-After` is present.
11. **Prefer Graph over CSOM/REST.** "Microsoft Graph consumes fewer resources than CSOM and REST to achieve the same functionality."
12. **Consider Graph Data Connect** for genuinely bulk extraction: "Solutions that need to extract a large volume of data from Microsoft Graph should use Microsoft Graph Data Connect instead of the Microsoft Graph REST APIs... without being subject to throttling limits." If you're doing a one-time multi-TB ingest, this is the sanctioned path.

### 9.4 `$batch` — use with care

- `POST /v1.0/$batch`, up to **20 requests** per batch.
- **Requests are evaluated individually against throttling limits and by resource units.** Batching saves round-trips/latency, **not** quota.
- A batch returns `200 OK` even when individual entries return `429`. You must inspect each entry's status.
- **SDKs do not auto-retry throttled requests inside a batch**: "If SDKs retry throttled requests automatically when they aren't batched, throttled requests that were part of a batch aren't retried automatically." You own that retry logic.
- Guidance: retry each failed sub-request using its own `Retry-After`, or resubmit the failures as a new batch after the longest `Retry-After` observed.
- For a delta-driven connector, `$batch` is most useful for the follow-up fan-out (per-item `listItem`/`permissions`/`versions` GETs), not for delta itself (delta is sequential by nature).

### 9.5 Retry wrapper worth having

```python
# Global, tenant-scoped throttle gate: on 429/503 EVERY worker stops, not just the caller.
import threading, time, random

class ThrottleGate:
    def __init__(self):
        self._until = 0.0
        self._cv = threading.Condition()

    def wait(self):
        with self._cv:
            while True:
                now = time.monotonic()
                if now >= self._until:
                    return
                self._cv.wait(self._until - now)

    def trip(self, seconds: float):
        with self._cv:
            self._until = max(self._until, time.monotonic() + seconds)
            self._cv.notify_all()

GATE = ThrottleGate()

def graph_get(http, auth, url, headers=None, attempts=8):
    for i in range(attempts):
        GATE.wait()                                    # respect a tenant-wide pause
        h = {"Authorization": f"Bearer {auth.token()}", **(headers or {})}
        r = http.get(url, headers=h)
        if r.status_code < 400:
            return r
        if r.status_code in (429, 503, 504):
            ra = r.headers.get("Retry-After")
            delay = float(ra) if ra and ra.replace(".", "").isdigit() else min(2 ** i, 300)
            GATE.trip(delay + random.uniform(0, 2))    # stop the whole fleet
            continue
        if r.status_code == 410:
            raise ResyncRequired(r.headers.get("Location"))
        r.raise_for_status()
    raise RuntimeError("retries exhausted")
```

**Sources §9**
- https://learn.microsoft.com/en-us/graph/throttling
- https://learn.microsoft.com/en-us/graph/throttling-limits
- https://learn.microsoft.com/en-us/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online
- https://learn.microsoft.com/en-us/graph/json-batching
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance
- https://learn.microsoft.com/en-us/graph/data-connect-concept-overview

---

## 10. PYTHON SDK — msgraph-sdk-python vs raw httpx + MSAL

### 10.1 State of the SDK

- Package: **`msgraph-sdk`**, latest **1.61.0** (released 2026-08-05), requires **Python ≥ 3.10**. GA (post-1.0). Beta endpoint is a separate package, `msgraph-beta-sdk`.
- Kiota-generated from the Graph OpenAPI/CSDL metadata. Core library (`msgraph-core`) provides retry handling, redirect handling, transparent auth, compression, paging helpers, batch requests.
- **Async-only.** Everything is `await`-based on top of `httpx`. There is no sync surface. If your daemon is synchronous, you're wrapping everything in `asyncio.run` / a loop thread.
- Auth is via **`azure-identity`**, not MSAL directly (`ClientSecretCredential`, `CertificateCredential`, `WorkloadIdentityCredential`, `DefaultAzureCredential`). MSAL is underneath azure-identity.
- Support caveat, verbatim from the SDK overview: "Microsoft CSS doesn't officially, support SDKs but Microsoft supports the HTTP request of the Microsoft Graph API call you're making." You are on GitHub issues for SDK bugs.

### 10.2 The gotchas that actually matter

1. **Install size / import time.** Verbatim from the install docs: "The Microsoft Graph SDK for Python is a fairly large package and may take a few minutes for the initial installation to complete." Thousands of generated modules. Cold-start and container-image size are real costs. On Windows you may need long-path support enabled.
2. **Deep, unreadable request-builder chains.** `graph_client.drives.by_drive_id(d).items.by_drive_item_id(i).delta.get(...)`. Discoverability is poor and refactors are painful.
3. **`Prefer` headers and instance annotations are the friction point.** The connector depends on `Prefer: deltashowremovedasdeleted, deltatraversepermissiongaps` and on reading `@microsoft.graph.downloadUrl`. Both are awkward in the typed model: you set headers through `RequestConfiguration(headers=...)`, and instance annotations land in `additional_data` rather than as typed properties. Similarly `deltaExcludeParent`.
4. **Following a persisted `deltaLink` URL.** Your cursor is a full URL. Feeding an arbitrary URL back into the typed builders means using `with_url(...)` on the request builder — supported, but it is the escape hatch, not the happy path, and it's the single most important operation in the connector.
5. **`$select` on delta with generated models**: fields you didn't select are `None`, indistinguishable from "server said null". You must track your own `$select` contract.
6. **The 302 on `/content`.** The SDK's redirect handler may follow it and/or buffer the whole body into memory. For multi-GB files you want raw streaming with explicit 302 handling — which means dropping to `httpx` anyway.
7. **Batching**: `msgraph-core` has `BatchRequestContent`/`BatchRequestContentCollection`, but as noted, throttled sub-requests are not auto-retried.
8. **Error surface**: `msgraph.generated.models.o_data_errors.o_data_error.ODataError` (and `kiota_abstractions.APIError`). You need to reach into `.response_status_code` and `.response_headers` to get `Retry-After` and the 410 `Location` — doable, but less obvious than reading an `httpx.Response`.

### 10.3 Recommendation

**Use raw `httpx` + `msal` for the sync/crawl hot path. Optionally use `msgraph-sdk` for low-volume control-plane work.**

Reasoning specific to this connector:
- The hot path is exactly **four** HTTP shapes: `GET /sites...`, `GET .../drives`, `GET .../root/delta` (+ follow opaque nextLink/deltaLink URLs), `GET .../content` (+ follow a 302). A typed SDK buys nearly nothing for four endpoints.
- Every hard requirement — custom `Prefer` headers, `deltaExcludeParent`, following persisted opaque URLs, reading `@microsoft.graph.downloadUrl`, precise `Retry-After` / 410-`Location` handling, a fleet-wide throttle gate, streaming multi-GB bodies — is *easier* with a plain HTTP client and *fought against* by the generated one.
- `msal` (`ConfidentialClientApplication.acquire_token_for_client`) is small, sync, battle-tested, and already caches. `azure-identity` + the SDK pull in a much larger tree.
- Delta responses are best consumed as raw dicts anyway: `deleted`, `package`, `@microsoft.graph.downloadUrl`, `@microsoft.graph.sharedChanged` and `sharepointIds` are precisely the fields that are annotations or open dictionaries.

Where the SDK **is** worth it: one-off/low-volume operations where the typed model saves you reading docs — creating and renewing subscriptions, `POST /sites/{id}/permissions` during onboarding, enumerating `columns`/`contentTypes`. If you're a small team unfamiliar with Graph, using the SDK there and httpx in the crawler is a reasonable split.

**What production connectors actually do:** raw HTTP with a thin hand-rolled client. Every large-scale SharePoint ingester I'm aware of (search indexers, DLP scanners, backup vendors) ends up there, because they need: a shared token provider, a tenant-scoped adaptive throttle gate, streaming downloads, checkpointable cursors on opaque URLs, and structured logging of `request-id` / `client-request-id` for support escalation. None of that is what a generated SDK optimizes for.

Practical additions to your hand-rolled client:
- Send `client-request-id: {uuid4}` on every request and log the response's `request-id` + `client-request-id`. Microsoft support will ask for exactly these.
- Log `Retry-After`, `Location`, and HTTP status on every non-2xx. Never log URLs containing a `downloadUrl` or a delta `token`.
- Reuse one `httpx.Client` (connection pooling) per tenant with `http2=True`.

```python
# Minimal production-shaped client surface for this connector.
class SharePointSource:
    def __init__(self, tenant_id, client_id, client_secret, *, company, app_name, version):
        self.auth = GraphAuth(tenant_id, client_id, client_secret=client_secret)
        self.client = GraphClient(self.auth, company=company, app_name=app_name, version=version)

    # (b) enumerate drives (document libraries) for a site
    def drives_for_site(self, site_id: str) -> list[dict]:
        url = (f"{GRAPH}/sites/{site_id}/drives"
               f"?$select=id,name,driveType,webUrl,createdDateTime,lastModifiedDateTime")
        out, page = [], self.client.get(url)
        while True:
            out.extend(page.get("value", []))
            nxt = page.get("@odata.nextLink")
            if not nxt:
                return out
            page = self.client.get(nxt)

    def sites(self) -> list[dict]:
        """All sites in tenant. Requires Sites.Read.All; not available under Sites.Selected."""
        url = f"{GRAPH}/sites?$select=id,name,webUrl,isPersonalSite,siteCollection&$top=200"
        out, page = [], self.client.get(url)
        while True:
            out.extend(page.get("value", []))
            nxt = page.get("@odata.nextLink")
            if not nxt:
                return out
            page = self.client.get(nxt)
```

**Sources §10**
- https://learn.microsoft.com/en-us/graph/sdks/sdks-overview
- https://learn.microsoft.com/en-us/graph/sdks/sdk-installation
- https://learn.microsoft.com/en-us/graph/tutorials/python-app-only
- https://github.com/microsoftgraph/msgraph-sdk-python
- https://pypi.org/project/msgraph-sdk/
- https://learn.microsoft.com/en-us/graph/json-batching

---

## 11. MAPPING: Graph → connector interface

### 11.1 `capabilities`

| Capability | Graph answer | Clean? |
|---|---|---|
| `stable_object_id` | `f"{drive_id}:{driveItem.id}"` — stable across rename and move **within a drive** | ⚠️ **Not clean.** `driveItem.id` is unique only *within* a drive. Cross-drive/cross-library moves mint a new id and appear as delete+create with **no correlation key**. `sharepointIds.listItemUniqueId` is a stabler GUID within a site but is not contractually documented as a durable identity. Report `stable=True` with a documented caveat, or `stable_within_container=True`. |
| `change_feed` | Yes — `/drives/{id}/root/delta` + optional webhook doorbell on `/drives/{id}/root` | ✅ Clean, with the caveats that it's *state-based not event-based*, duplicates are expected, and it can demand a full resync (410). |
| `hash_without_download` | Yes — `file.hashes.quickXorHash`, returned in the delta feed via `$select=file` | ⚠️ **Not clean.** Only `quickXorHash` on SPO/ODB (no SHA-1, no SHA-256; `sha256Hash` is documented as "isn't supported. Don't use."). Proprietary, base64, requires a custom implementation to verify locally. Absent for packages (OneNote), malware-quarantined items, and items with `pendingOperations`. |
| `permissions` | Yes — `/drives/{d}/items/{i}/permissions`, or delta with `Prefer: hierarchicalsharing` / `deltashowsharingchanges` | ⚠️ **Not clean, and expensive.** 5 RU per permission call / per `$expand=permissions`. Full-fidelity permission tracking requires **`Sites.FullControl.All`** — an unacceptable ask for many read-only deployments. Permission model is SharePoint groups + Entra groups + sharing links + inheritance; flattening it to a principal list requires extra Graph calls (group expansion) and is lossy. |

### 11.2 `list_changes(cursor) -> ChangeBatch`

| Connector field | Graph source | Notes / non-clean |
|---|---|---|
| `cursor` (in) | persisted `@odata.deltaLink` URL, per drive | ⚠️ **The cursor is per-drive, not per-connector.** If your connector spans N libraries, one opaque cursor is not enough — the cursor must be a **map** `{drive_id: deltaLink}` plus a site/drive-discovery watermark. This is the single biggest interface mismatch. |
| `cursor` (out) | `@odata.deltaLink` from the last page | Persist the **whole URL** (it encodes `$select`), and only after the batch is durably applied. |
| pagination | follow `@odata.nextLink` until `@odata.deltaLink` | Mid-crawl `nextLink` is itself a resumable checkpoint. |
| `observations` | delta items **without** `deleted`; map `file`/`folder`/`package` facets | ⚠️ Duplicates within one batch are expected — "use the last occurrence you see." Dedupe by id, last-wins, in feed order. Ancestor folders appear even when unchanged (suppress with `deltaExcludeParent`). `parentReference.path` is **always absent** — you must materialize paths yourself. |
| `deletions` | delta items **with** a non-null `deleted` facet | ⚠️ On ODB/SPO these rows omit `name` (and `cTag`), so a deletion may be **id-only**. Soft vs permanent delete is indistinguishable. Folder deletes may not emit rows for every descendant — cascade locally, and "only delete a folder locally if it is empty after syncing all the changes." Permission-loss removals only appear as deletes if you send `Prefer: deltashowremovedasdeleted`. |
| `is_full_snapshot` | `True` when: no stored cursor (first run), **or** after an `HTTP 410 Gone` resync (`resyncChangesApplyDifferences` / `resyncChangesUploadDifferences`) | ✅ Maps cleanly and is **required** — Graph will force a full resync and there is no way to opt out. Reconcile deletions by set-difference against your prior index; the resync response does *not* enumerate deletions. |
| **Moves/renames** | Same id, changed `name` / `parentReference.id` | ⚠️ Within a drive: clean (an update). **Cross-drive: appears as `deletion` + `observation` with different ids.** If your `ChangeBatch` has no "moved" concept, cross-library moves will look like data loss. |
| **New drives/sites** | Not in any drive's delta | ⚠️ **Gap.** `list_changes` on drive cursors will never tell you a *new library or site* appeared. You need a separate discovery pass (`GET /sites`, `GET /sites/{id}/drives`), or `/sites` webhooks, or beta site-delta. Fold a discovery watermark into your cursor. |

### 11.3 Per-object operations

| Connector method | Graph call | Notes / non-clean |
|---|---|---|
| `get_object(id)` | `GET /drives/{driveId}/items/{itemId}` | ✅ Clean. `$select` explicitly; `sharepointIds` and `publication` are **not** returned by default. 1 RU. |
| `get_content(id)` | `GET /drives/{d}/items/{i}/content` → 302 → stream `Location`; or `$select=@microsoft.graph.downloadUrl` | ⚠️ Pre-authenticated URL expires in **minutes** (docs conflict: driveItem says 1 hour, get-content says minutes — assume minutes). Never cache or queue it; no `Authorization` header on the redirect target; `Range` goes on the download URL, not on `/content`. **`package` items (OneNote) have no meaningful content**; `.aspx` returns raw page markup, not text. Egress capped at 400 GB/h/app/tenant. |
| `get_metadata(id)` | `GET /drives/{d}/items/{i}` for file metadata; **plus** `?$expand=listItem($expand=fields)` for SharePoint columns | ⚠️ **Not clean — two APIs.** Custom columns, content type, and check-out user are invisible to the drive API. `fields` keys are *internal* names with `_x0020_` encoding; managed-metadata and lookup columns come back as semi-structured shapes. Doing the `$expand` on delta is possible but inflates pages. |
| `get_permissions(id)` | `GET /drives/{d}/items/{i}/permissions` | ⚠️ **Not clean, and the most expensive operation in the system.** 5 RU each (≈500 calls/min ceiling on a 5k-seat tenant). Returns `permission[]` with `roles`, `grantedToV2`/`grantedToIdentitiesV2`, `link`, `inheritedFrom`, `shareId`. Group principals need separate expansion. Inheritance means most items have no unique permissions — use `Prefer: hierarchicalsharing` to get the hierarchy root instead of polling every item. Full-fidelity permission change tracking requires `Sites.FullControl.All`. |
| `resolve_path(id)` | **No single call.** Walk `parentReference.id` up to `root`, or use `driveItem.webUrl`, or `GET /drives/{d}/items/{i}?$select=parentReference` and read `parentReference.path` | ⚠️ **Not clean.** Delta **never** returns `parentReference.path` ("The `parentReference` property on items won't include a value for **path**"). A direct `GET` on the item *does* return a path like `/drive/root:/Folder/Sub`, but that's 1 RU per item — unusable at scale. **You must maintain your own id→(parent_id, name) tree and materialize paths locally**, and on a folder rename/move re-derive every descendant's path yourself, because delta does not re-emit descendants. This is mandatory work, not an optimization. `webUrl` is a usable display path but is URL-encoded, locale-affected, and changes on rename. |

### 11.4 Summary of the non-clean mappings

1. **Cursor is per-drive, not per-connector.** A single opaque cursor cannot represent a multi-library connector; it must be a map plus a discovery watermark. Site/library *creation* is outside every drive's delta.
2. **`resolve_path` has no server-side answer at scale.** Delta strips `path` and does not re-emit descendants on folder rename/move. Local tree materialization is mandatory.
3. **Cross-drive moves break object identity.** delete+create with no correlation key. Heuristic-only recovery via hash+size+name.
4. **`get_metadata` spans two APIs** (drive + lists) if SharePoint columns/content types matter, and a third and fourth for site pages and OneNote.
5. **Hashes are `quickXorHash`-only** on SPO/ODB — proprietary, base64, sometimes absent. `sha256Hash` is explicitly unsupported.
6. **Permissions are read-only-hostile**: 5 RU each, and faithful change tracking needs `Sites.FullControl.All`.
7. **`is_full_snapshot` is not optional** — 410 resync is a normal operating condition, and the resync does not enumerate deletions (set-difference required).
8. **Notifications carry no item identity** — `updated` on the drive root only. They are a doorbell; delta is the source of truth. Max latency 6 hours, so a periodic delta safety net (≤ once/day per Microsoft) is required.
9. **Deletion semantics are lossy**: soft vs permanent is indistinguishable; deletion rows may be id-only; folder deletes may not cascade in the feed.
10. **`cTag` is unusable from the delta feed on SPO/ODB** (omitted), and absent on folders — so the documented "use cTag to decide whether to re-download" advice needs replacing with `quickXorHash`/`eTag`.

---

## Appendix: consolidated permission recommendation

For a read-only document sync connector on SharePoint Online + OneDrive for Business:

| Scenario | Application permissions |
|---|---|
| Per-site onboarding, least privilege (**default**) | `Sites.Selected` + per-site `read` role grants |
| Tenant-wide SharePoint crawl with site discovery | `Sites.Read.All` |
| Tenant-wide OneDrive crawl | `Files.Read.All` + `User.Read.All` (to enumerate users' drives) |
| Any of the above **plus** faithful permission-change tracking | add `Sites.FullControl.All` — flag this loudly to security review; it is a full-control grant for a read-only product |

Never needed for read-only: `Files.ReadWrite.All`, `Sites.ReadWrite.All`.

## Appendix: all URLs consulted

- https://learn.microsoft.com/en-us/graph/auth-v2-service
- https://learn.microsoft.com/en-us/graph/permissions-selected-overview
- https://learn.microsoft.com/en-us/graph/api/site-post-permissions
- https://learn.microsoft.com/en-us/graph/api/resources/drive?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/drive-list?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/site-list?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/driveitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/driveitem-delta?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/deleted?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/hashes?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/file?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/onedrive/developer/code-snippets/quickxorhash
- https://learn.microsoft.com/en-us/graph/api/driveitem-get-content?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/listitem?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/api/resources/subscription?view=graph-rest-1.0
- https://learn.microsoft.com/en-us/graph/change-notifications-overview
- https://learn.microsoft.com/en-us/graph/change-notifications-delivery-webhooks
- https://learn.microsoft.com/en-us/graph/change-notifications-lifecycle-events
- https://learn.microsoft.com/en-us/graph/throttling
- https://learn.microsoft.com/en-us/graph/throttling-limits
- https://learn.microsoft.com/en-us/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online
- https://learn.microsoft.com/en-us/graph/json-batching
- https://learn.microsoft.com/en-us/onedrive/developer/rest-api/concepts/scan-guidance
- https://learn.microsoft.com/en-us/graph/sdks/sdks-overview
- https://learn.microsoft.com/en-us/graph/sdks/sdk-installation
- https://learn.microsoft.com/en-us/graph/tutorials/python-app-only
- https://learn.microsoft.com/en-us/graph/api/resources/recyclebin?view=graph-rest-beta
- https://pypi.org/project/msgraph-sdk/
- https://github.com/microsoftgraph/msgraph-sdk-python
