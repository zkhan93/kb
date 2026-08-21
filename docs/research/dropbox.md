# Dropbox API — read-only document sync connector (Python)

Research date: 2026-08-21. Verified against live docs; the authoritative field-level source is the
Stone spec repo (`dropbox/dropbox-api-spec`), which is what generates the HTTP reference page. The
HTML reference page at `dropbox.com/developers/documentation/http/documentation` is client-rendered
JS, so it cannot be scraped — field/route claims below were taken from the Stone `.stone` files
(same content, machine-readable) plus the developer guides.

Primary sources used throughout:
- https://www.dropbox.com/developers/documentation/http/documentation (API v2 HTTP reference)
- https://github.com/dropbox/dropbox-api-spec (`files.stone`, `auth.stone`, `team.stone`, `sharing.stone`) — the generator input for the reference above
- https://developers.dropbox.com/oauth-guide
- https://developers.dropbox.com/detecting-changes-guide
- https://developers.dropbox.com/dbx-team-files-guide
- https://www.dropbox.com/developers/reference/path-root-header-modes
- https://www.dropbox.com/developers/reference/content-hash
- https://www.dropbox.com/developers/reference/webhooks
- https://developers.dropbox.com/error-handling-guide
- https://developers.dropbox.com/dbx-performance-guide
- https://dropbox-sdk-python.readthedocs.io/en/latest/api/dropbox.html
- https://github.com/dropbox/dropbox-sdk-python

---

## 1. AUTH — OAuth2 for a server-side daemon

Sources: https://developers.dropbox.com/oauth-guide ,
https://github.com/dropbox/dropbox-api-spec (`auth.stone`, `files.stone`, `team.stone` route `scope` attrs),
https://developers.dropbox.com/dbx-team-files-guide ,
https://www.dropbox.com/developers/reference/path-root-header-modes

### Flow

Use the **authorization code flow with `token_access_type=offline`**. Dropbox access tokens are
short-lived (~4 hours); there is no client-credentials flow for user data. A daemon therefore needs a
one-time human authorization to mint a refresh token, then refreshes forever headlessly.

```
GET https://www.dropbox.com/oauth2/authorize
  ?client_id=APP_KEY
  &response_type=code
  &token_access_type=offline          # <- REQUIRED to get a refresh_token
  &redirect_uri=...                   # optional; omit for the copy-paste code flow
  &scope=files.metadata.read files.content.read sharing.read account_info.read  # optional, see below
  &include_granted_scopes=user        # optional incremental auth
```

Then exchange:

```
POST https://api.dropboxapi.com/oauth2/token
  grant_type=authorization_code & code=... & client_id=... & client_secret=...
  (& redirect_uri=... if one was used)
-> { access_token, expires_in: 14400, refresh_token, scope, account_id / team_id, uid }
```

Refresh (no user interaction, refresh token does not expire unless revoked/app-unlinked):

```
POST https://api.dropboxapi.com/oauth2/token
  grant_type=refresh_token & refresh_token=... & client_id=... & client_secret=...
-> { access_token, expires_in, token_type: "bearer" }   # note: no new refresh_token
```

PKCE (`code_challenge`/`code_challenge_method=S256`, `code_verifier` matching
`[0-9a-zA-Z\-\.\_\~]{43,128}`) is for clients that cannot keep a secret. A server daemon **can** keep
a secret, so use `client_secret` and skip PKCE.

`token_access_type` values: `offline` (short-lived access token + refresh token — what you want),
`online` (short-lived only), `legacy` (long-lived; deprecated, not available to new apps).

Revocation: `POST /2/auth/token/revoke` kills the access token **and its refresh token and all sibling
access tokens**. Do not call it as a "logout" in a daemon.

### Exact scopes for read-only listing + download + metadata

Taken from the `scope = "..."` attribute on each route in the Stone spec:

| Need | Scope |
|---|---|
| `/files/list_folder`, `/list_folder/continue`, `/list_folder/longpoll`, `/list_folder/get_latest_cursor`, `/files/get_metadata`, `/files/search_v2`, `/files/list_revisions` | `files.metadata.read` |
| `/files/download`, `/files/export`, `/files/get_temporary_link`, `/files/get_thumbnail*`, `/files/download_zip` | `files.content.read` |
| `/sharing/list_folders`, `/sharing/list_file_members`, `/sharing/get_folder_metadata`, `/sharing/get_file_metadata` (i.e. **permissions**) | `sharing.read` |
| `/users/get_current_account` (needed to read `root_info` for path-root) | `account_info.read` |

Minimum viable read-only connector: **`account_info.read`, `files.metadata.read`,
`files.content.read`** — plus **`sharing.read`** if you want ACLs/members.

Do **not** request `files.content.write`, `files.metadata.write`, `sharing.write`,
`files.permanent_delete`. Scopes are chosen in the App Console *Permissions* tab; the `scope` query
param can only narrow to a subset of what the app is configured for. If a token lacks a scope the
call fails with `missing_scope` + `TokenScopeError.required_scope` (HTTP 401).

Also relevant: app **access type** is fixed at app creation — *App folder* (sandboxed to
`/Apps/<name>`) vs *Full Dropbox*. A sync connector almost always needs Full Dropbox. This cannot be
changed later without recreating the app.

### Python SDK automatic refresh

`dropbox.Dropbox(oauth2_refresh_token=..., app_key=..., app_secret=...)` — the client calls
`check_and_refresh_access_token()` before each request and silently mints a new access token when the
cached one is missing/expired. You can also pass `oauth2_access_token` +
`oauth2_access_token_expiration` (a `datetime`) to reuse a cached token across process restarts, and
`scope=[...]` to down-scope the refreshed token. There is no callback hook to persist the new access
token, so a short-lived process will refresh on every start (cheap, but it is a network round trip —
cache `expiration` if you care).

For the interactive one-time bootstrap: `dropbox.DropboxOAuth2FlowNoRedirect(app_key, app_secret,
token_access_type='offline')` → `.start()` gives the URL, `.finish(code)` returns an
`OAuth2FlowNoRedirectResult` with `.refresh_token`.

### Business / Team apps

Two independent axes: **which API** (User endpoints vs Team endpoints) and **which token**
(user-linked vs team-linked).

- A **team-linked token** is issued when the app requests any Team-API scope. It belongs to the
  *team*, not to the admin who authorized it. Relevant read scopes:
  - `team_data.member` — `/team/namespaces/list`, `/team/namespaces/list/continue`; also required to
    use `Dropbox-API-Select-User`.
  - `members.read` — `/team/members/list_v2`, `/team/members/get_info_v2` (enumerate members and
    their `team_member_id` `dbmid:...`).
  - `team_info.read` — `/team/get_info`.
  - `team_data.content.read` — team-owned content access.
  - `sessions.list`, `groups.read`, `team_data.governance.write` (event log / legal hold) — not
    needed for read-only sync; note the event-log route (`/team_log/get_events`) needs
    `events.read`.
- **`Dropbox-API-Select-User: dbmid:AAA...`** — with a team token, issue *User API* calls **as** that
  member. Scoped to what that member can see. Requires `team_data.member`. Errors:
  `invalid_select_user` (member no longer on team).
- **`Dropbox-API-Select-Admin: dbmid:AAA...`** — issue User API calls **as a team admin**. Routes
  opt in via `select_admin_mode`; `list_folder`, `get_metadata`, `download`, `export` all declare
  `select_admin_mode = "whole_team"`, meaning admin mode reaches all team content without
  per-member permission juggling. Errors: `invalid_select_admin` (not an admin).
  The team-files guide explicitly calls out that `Dropbox-API-Select-Admin` +
  `/team/namespaces/list` + `/files/list_folder` "enables an app to efficiently enumerate all team
  content" — that is the recommended shape for a team-wide read-only crawler.
- **`Dropbox-API-Path-Root`** — re-roots relative paths. Three modes:
  - `{".tag":"home"}` — member's home namespace (default when header absent).
  - `{".tag":"root","root":"7"}` — asserts `7` is the user's *current* root namespace; if their team
    membership changed, HTTP **422** `invalid_root` (response carries the new namespace id) — catch
    it, refresh `root_info`, retry.
  - `{".tag":"namespace_id","namespace_id":"2"}` — any namespace the caller can access; HTTP **422**
    `no_permission` if not.
  Get the ids from `/users/get_current_account` → `root_info`:
  `{".tag":"team", "root_namespace_id":"7", "home_namespace_id":"1", "home_path":"/Sarah"}` when the
  team has a team space (`has_team_shared_dropbox: true`), or `{".tag":"user",
  "root_namespace_id":"1","home_namespace_id":"1"}` otherwise.
  **This is the #1 team gotcha: without the header, a team-space team's API calls see only the
  member folder and cannot reach team-space content at all.**

Practical team crawl shape: team token → `/team/members/list_v2` for `dbmid`s → for each member (or
once as admin) `/users/get_current_account` to learn `root_namespace_id` → set
`Dropbox-API-Path-Root: {".tag":"root","root":<id>}` → `/files/list_folder` recursive from `""`.
Alternatively `/team/namespaces/list` to enumerate namespaces and crawl each with
`{".tag":"namespace_id", ...}` — this is the only way to get a clean per-namespace, dedup-friendly
view (see §7).

---

## 2. LISTING + DELTA

Sources: `files.stone` route/struct definitions; https://developers.dropbox.com/detecting-changes-guide ;
https://www.dropbox.com/developers/reference/webhooks

### `/files/list_folder`

`ListFolderArg`:

| field | type / default | note |
|---|---|---|
| `path` | `PathROrId` | `""` = root; also accepts `id:...` or `ns:...` |
| `recursive` | Boolean = false | spec explicitly warns: "In some cases, setting `recursive` to `true` may lead to performance issues or errors, especially when traversing folder structures with a large number of items. A workaround … set `recursive` to `false` and traverse subfolders one at a time." |
| `include_media_info` | Boolean = false | **deprecated**, no effect since 2019-12-02 |
| `include_deleted` | Boolean = false | needed for full-snapshot tombstones; delta always includes deletions |
| `include_has_explicit_shared_members` | Boolean = false | adds `has_explicit_shared_members` per file |
| `include_mounted_folders` | Boolean = **true** | mounted shared/team/app folders |
| `limit` | UInt32 1..2000, optional | approximate; can return slightly more |
| `shared_link` | `SharedLink?` | list a shared link's contents; **non-recursive only** |
| `include_property_groups` | `TemplateFilterBase?` | custom properties |
| `include_non_downloadable_files` | Boolean = **true** | Google Docs / Paper etc. |
| `include_restorable_info` | Boolean = false | adds `is_restorable` |

`ListFolderResult`: `entries: List(Metadata)`, `cursor: ListFolderCursor`, `has_more: Boolean`.
Errors: `ListFolderError = { path: LookupError, template_error }`.
Auth: `"app, user"`; scope `files.metadata.read`.

Note in spec: `auth.RateLimitError` may be returned "if multiple `list_folder` or
`list_folder/continue` calls with same parameters are made simultaneously by same API app for same
user. If your app implements retry logic, please hold off the retry until the previous request
finishes." → **serialize per (user, cursor). Never run two continue loops on the same cursor.**

### `/files/list_folder/continue`

Arg: `{cursor}`. Result: same `ListFolderResult`.
Errors: `ListFolderContinueError = { path: LookupError, reset }`.
`reset` = "the cursor has been invalidated. Call `list_folder` to obtain a new cursor." Surfaces as
HTTP **409** with `{"error_summary":"reset/...","error":{".tag":"reset"}}`.

### Cursor semantics

- The cursor is an opaque pointer to "the folder at a particular time", and it **encodes the
  original `ListFolderArg` parameters**. You cannot change `recursive`, `include_deleted`,
  `include_mounted_folders`, `path`, etc. on a continue — you must start a new `list_folder`.
- Two roles, same token: pagination (`has_more=true`) and delta (`has_more=false`, call later).
  Identical handling.
- Cursors are "long-lived, but may expire if unused for an extended time." **No documented TTL.**
  Treat as: persist, but always be able to recover from `reset`.
- Guidance from the changes guide: "always update to the latest returned cursor — even if no results
  are returned."
- `include_media_info=true` cursors are **not accepted by longpoll**.

### What triggers a cursor reset, and recovery

Documented/observed triggers: extended non-use; Dropbox-side maintenance resetting cursor state;
account/namespace restructuring (team migration to team space, root namespace change, shared folder
unmount/remount); switching path-root under the same cursor; app permission/scope changes narrowing
visibility.

Recovery = **full re-crawl**, and it is unavoidable:

1. `list_folder(path, recursive=True, include_deleted=True)`, paginate to `has_more=false`.
2. Treat the result as a **full snapshot**: everything you hold locally that did **not** appear is a
   deletion (this is why your `ChangeBatch.is_full_snapshot` flag matters — reset is the one case you
   must emit it).
3. Store the new cursor atomically with the snapshot watermark.

`/files/list_folder/get_latest_cursor` (same `ListFolderArg`, returns only `{cursor}`) is the
forward-only shortcut: use it when you deliberately want "changes from now on" and do not need
existing content. Do **not** use it for reset recovery of an existing sync state — you would silently
lose the deletions that happened while the cursor was dead.

### `/files/list_folder/longpoll`

- Host: **`https://notify.dropboxapi.com/2/files/list_folder/longpoll`** — different host from
  `api.dropboxapi.com`.
- `auth = "noauth"`: **send no Authorization header.** Sending one is an error. The cursor itself is
  the credential.
- Arg: `cursor` (from `list_folder`/`continue`), `timeout` UInt64 **min 30, max 480**, default 30
  (seconds).
- "The request will block for at most this length of time, **plus up to 90 seconds of random jitter**
  added to avoid the thundering herd problem." → your HTTP client read timeout must be
  `timeout + 90 + slack`, else you will spuriously time out. This is the single most common longpoll
  bug.
- Result: `{changes: Boolean, backoff: UInt64?}`. If `changes` is true → call
  `list_folder/continue`. If `backoff` is present → **sleep at least that many seconds before
  longpolling again** (this is how Dropbox sheds load; honour it).
- Error: `ListFolderLongpollError = { reset }`.
- Spec: "This endpoint is useful mostly for client-side apps." A server daemon watching many accounts
  needs one held connection per account — that scales badly past a few hundred. Use **webhooks** for
  many accounts, longpoll for low-latency on few accounts.
- `changes=true` does not mean *your* watched subtree changed in a way you care about; it means the
  namespace behind that cursor changed. Always reconcile via `continue`.
- Longpoll does **not** cover sharing-setting/metadata-only changes (see the changes guide's
  "Important Limitation": these mechanisms "will not indicate changes to sharing settings or other
  metadata").

### App webhooks

- Registration: GET to your URI with `?challenge=...`; echo the raw challenge in the body with
  `Content-Type: text/plain` and `X-Content-Type-Options: nosniff`. **10 second** budget.
- Notification: `POST` with `X-Dropbox-Signature` = hex HMAC-SHA256 of the **raw request body**
  keyed by your **app secret**. Verify with a constant-time compare before parsing.
- Payload contains **only account ids, no file data**:
  ```json
  {"list_folder": {"accounts": ["dbid:AAH4f99T0taONIb-OurWxbNQ6ywGRopQngc"]},
   "delta":       {"users": [12345678]}}
  ```
  (`delta.users` is legacy API-v1 user ids; use `list_folder.accounts`.)
- **Required follow-up:** for each account id, look up your stored cursor and call
  `/files/list_folder/continue`. The webhook is a doorbell, not a diff.
- Respond **fast** (ack within 10s, do the crawl on a queue). Retries use exponential backoff over
  ~10 minutes; the webhook is **disabled** after >35 errors in 10 minutes with a >4.5% failure rate.
- Requires `files.metadata.read`. Notifications are coalesced/debounced — expect one webhook for a
  burst of changes, and expect duplicates. Idempotency is on you.
- Team-linked apps use the Business/team webhook variant; an app-folder app only gets notified about
  its own folder.

---

## 3. METADATA MODEL

Source: `files.stone` in https://github.com/dropbox/dropbox-api-spec (generator input for
https://www.dropbox.com/developers/documentation/http/documentation)

`Metadata` is a **closed union** with tags `file` | `folder` | `deleted`, and these **common** fields
inherited by all three:

- `name: String` — last path component incl. extension, never contains a slash
- `path_lower: String?` — lowercased full path, starts with `/`; **null if the item is not mounted**
- `path_display: String?` — cased path, "display purposes only"; null if not mounted
- `parent_shared_folder_id: SharedFolderId?` — **deprecated**, use `*SharingInfo.parent_shared_folder_id`
- `preview_url: String?`

### `FileMetadata extends Metadata`

`id: Id` ("A unique identifier for the file", `id:...`), `client_modified: DropboxTimestamp`
(client-supplied, "should only be used for display purposes … and not, for example, to determine if a
file has changed"), `server_modified: DropboxTimestamp`, `rev: Rev`, `size: UInt64`,
`media_info: MediaInfo?` (**never set on `list_folder`/`continue` results since 2019-12-02**),
`symlink_info: SymlinkInfo?` (`{target}`), `sharing_info: FileSharingInfo?`,
`is_downloadable: Boolean = true`, `export_info: ExportInfo?`,
`property_groups: List(PropertyGroup)?`, `has_explicit_shared_members: Boolean?` (only if requested),
`content_hash: Sha256HexHash?`, `file_lock_info: FileLockMetadata?`, `is_restorable: Boolean?`.

### `FolderMetadata extends Metadata`

`id: Id`, `shared_folder_id: SharedFolderId?` (**deprecated**, use `sharing_info`),
`sharing_info: FolderSharingInfo?`, `property_groups: List(PropertyGroup)?`.
No `rev`, no `size`, no timestamps — **folders have no modification time in the API.**

### `DeletedMetadata extends Metadata` — **the answer you needed**

```
struct DeletedMetadata extends Metadata
    "Indicates that there used to be a file or folder at this path, but it no longer exists."
    is_restorable Boolean?
```

**`DeletedMetadata` has NO `id`.** It has only the inherited `name`, `path_lower`, `path_display`,
(deprecated) `parent_shared_folder_id`, `preview_url`, plus `is_restorable`. It also has **no `rev`,
no timestamp, and no file/folder discriminator** — you cannot tell from the entry alone whether a
file or a folder (or a whole subtree) was removed.

Dropbox's own support answer on why: "The 'deleted' entry just indicates that something used to exist
at that path, but does not itself have the id of that item (or item(s)) that used to be there. This is
by design due to how the Dropbox filesystem is implemented."
(https://www.dropboxforum.com/t5/Dropbox-API-Support-Feedback/Differentiating-between-deletes-and-updates-while-processing/m-p/163477)

**Consequence for the connector: the change feed is path-keyed on the deletion side and id-keyed on
the observation side.** You must maintain your own `path_lower -> (id, type)` index to translate a
tombstone into an object id, and when the tombstone is a folder you must cascade the delete to every
descendant path you hold. The spec's own processing recipe says exactly this: "For each
`DeletedMetadata`, if your local state has something at the given path, remove it and all its
children."

### Is `id` stable across renames AND moves?

**Yes — within a namespace.** `id:` is the filesystem-object identity; renames and moves preserve it,
and `rev` is unchanged by a pure move/rename (content did not change). `id` is also accepted anywhere
a path is (`path: "id:a4ayc_80_OEAAAAAAAAAXw"`), which is the intended durable handle.

Caveats that break naive "id is forever":
- **Delete + restore** or delete + re-upload at the same path yields a **new** `id`.
- **Copy** yields a new `id`. **Move across namespaces** (e.g. member folder → team folder, or into/
  out of a shared folder) is not guaranteed to preserve the id, and in the delta stream typically
  appears as a delete in the source namespace and an add in the destination namespace with a
  different id.
- Shared-folder unmount/remount can present the content with different ids to the observing member.
- Ids are **namespace-relative in practice**: the same underlying file seen through two namespaces is
  the same `id` only when it is genuinely the same object in one namespace observed via two mount
  points; cross-team shares can differ. Do not assume global uniqueness across teams.

### What exactly changes `rev`?

`rev` is "a unique identifier for the current revision of a file … can be used to detect changes and
avoid conflicts." It changes on, and only on, the creation of a **new file revision**:
- new content uploaded (`/files/upload`, upload session finish) — even if byte-identical content is
  re-uploaded, a new revision is created and `rev` changes while `content_hash` stays the same;
- restore of an older revision (`/files/restore`) — creates a *new* revision with a new `rev`;
- for Paper/Google Docs, an edit of the doc.

`rev` does **not** change on: rename, move, sharing/ACL changes, member changes, lock/unlock, custom
property changes, or `client_modified` metadata-only differences. Folders have no `rev` at all.

**Therefore: `rev` is your content-version key, not your change key.** `rev` changed ⇒ re-download.
`rev` same but `path_lower` changed ⇒ rename/move, no re-download. `rev` same and path same but the
entry reappeared ⇒ metadata-only or spurious; use `content_hash` to confirm and skip.

---

## 4. CONTENT HASH

Source: https://www.dropbox.com/developers/reference/content-hash ,
reference implementations: https://github.com/dropbox/dropbox-api-content-hasher

Algorithm, exactly:

1. Split the file into **4 MiB blocks — 4,194,304 bytes** (`4 * 1024 * 1024`). The last block may be
   smaller.
2. `SHA-256` each block.
3. Concatenate the block digests **in file order**, as **raw 32-byte binary** (not hex).
4. `SHA-256` that concatenation; output **lowercase hex** (64 chars).

Empty file: zero blocks → the concatenation is the empty string → the hash is
`SHA256("")` = `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`. (That value is
literally the placeholder in the Stone examples.)

**Yes, it is fully computable locally without downloading** — that is the point. `FileMetadata.content_hash`
plus a local hash of your stored copy gives you a download-free integrity/change check. It is a plain
Merkle-ish construction with no salt and no server secret.

Gotchas:
- Common bug: hex-concatenating instead of binary-concatenating the block digests. Use `.digest()`,
  not `.hexdigest()`.
- Block boundaries are absolute file offsets, so you must stream in exact 4 MiB chunks; a chunk-size
  mismatch silently produces a wrong hash.
- `content_hash` is optional in the response (`Sha256HexHash?`). It is populated for normal files in
  `list_folder`/`get_metadata`, but treat absence as "unknown", not "empty file".
- The Python SDK has `auto_content_hash=True` by default (verifies downloads for you) and exposes
  `dropbox.dropbox_client.DropboxClientBase`-level helpers; there is also
  `dropbox.files.ContentHash`-style utilities in the content-hasher repo. Rolling your own 15-line
  version is fine and dependency-free.
- **Non-downloadable files (Google Docs / Paper) generally have no `content_hash`.** The exported
  bytes have `ExportMetadata.export_hash` instead — "a hash based on the exported file content …
  similar to content hash". See §6.

```python
import hashlib
BLOCK = 4 * 1024 * 1024
def dropbox_content_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(BLOCK)
            if not chunk:
                break
            h.update(hashlib.sha256(chunk).digest())   # BINARY digest, in order
    return h.hexdigest()
```

---

## 5. MOVES / RENAMES IN THE DELTA STREAM

Sources: `files.stone` `list_folder` doc-comment (the canonical "keep a local cache" recipe);
https://www.dropboxforum.com/discussions/101000014/handling-file-renamemove-in-the-api-fileslistfoldercontinue/427410 ;
https://www.dropboxforum.com/t5/Dropbox-API-Support-Feedback/Differentiating-between-deletes-and-updates-while-processing/m-p/163477

A rename or a move produces **two entries in the same (or a subsequent) `list_folder/continue`
batch**:

1. `{".tag": "deleted", "path_lower": "<old path>", "name": "<old name>"}` — **no id**.
2. `{".tag": "file", "id": "id:SAME_AS_BEFORE", "path_lower": "<new path>", "rev": "<unchanged>", ...}`.

So: **delete+add on the path axis, single stable id on the object axis.** It is not a single "moved"
entry, and there is no `previous_path` field anywhere in the API.

Practical consequences:

- **You cannot distinguish a move from (delete of A) + (unrelated add of B) by looking at the batch
  alone.** The only join key is the `id` you already have indexed against the old path. Algorithm:
  build the batch into a set; for each `deleted` entry, look up `path_lower` in your index to get the
  id; if that id also appears as a `file`/`folder` entry in the same batch (or already moved in your
  state), it is a **move**, not a deletion. Otherwise it is a real deletion.
- **Order within a batch is not guaranteed to put the delete first.** Buffer the whole batch (all
  `has_more` pages up to your commit point) and resolve deletes against adds *after* reading it, or
  you will emit a spurious deletion followed by a re-add.
- **A batch boundary can split the pair.** If the `deleted` lands in batch N and the new path in
  batch N+1, an id-keyed consumer that commits per batch will see delete-then-create. Two mitigations:
  (a) keep tombstones "soft" for a grace window and resurrect on id match; (b) key your emitted
  deletions by id (resolved via your path index) and let a later observation of the same id
  un-delete it. Do not hard-delete downstream documents on the first tombstone.
- **Folder rename = one `deleted` for the folder path + one `folder` entry at the new path.** You do
  **not** get per-descendant entries. Every descendant silently changed path. You must rewrite your
  whole subtree index yourself (the spec recipe says: remove it and all its children on delete; on a
  folder add, "store the new entry … but leave the children as they are"). Missing this is the
  classic bug where a folder rename orphans thousands of documents.
- Renaming a **shared folder** has been reported to come back as both new and deleted with
  additional churn (https://dropboxforum.com/t5/API-Support-Feedback/Renamed-shared-folder-reported-both-as-new-and-deleted-by-list/td-p/222965).
- **Case-only rename** (`/Foo/a.txt` → `/foo/a.txt` or `A.txt` → `a.txt`): the spec says explicitly
  "Changes to only the casing of paths won't be returned by `list_folder/continue`." Your
  `path_display` will go stale and you will never be told. If display casing matters, periodically
  re-`get_metadata` or accept drift.

---

## 6. NON-DOWNLOADABLE FILES

Sources: `files.stone` (`FileMetadata.is_downloadable`, `ExportInfo`, `ExportArg`, `ExportResult`,
`ExportMetadata`, `ExportError`, `DownloadError.unsupported_file`, `ListFolderArg.include_non_downloadable_files`)

- `FileMetadata.is_downloadable: Boolean = true`. When `false`, `/files/download` fails with
  `DownloadError.unsupported_file` — "This file type cannot be downloaded directly; use `export`
  instead."
- When `is_downloadable = false`, `export_info` **must** be set:
  `ExportInfo { export_as: String?, export_options: List(String)? }`. `export_as` is the default
  format; `export_options` are the additional formats accepted as `export_format`.
- `/files/export` (`host = "content"`, scope `files.content.read`, `style = "download"`,
  `is_preview = true`, `select_admin_mode = "whole_team"`):
  - Arg: `{path: ReadPath, export_format: String?}` — path may be `id:...`; format must be one of the
    file's `export_options`, else `ExportError.invalid_export_format`.
  - Result JSON (in the `Dropbox-API-Result` header): `{export_metadata: ExportMetadata,
    file_metadata: FileMetadata}`; the body is the exported bytes.
  - `ExportMetadata { name, size: UInt64, export_hash: Sha256HexHash?, paper_revision: Int64? }`.
  - Errors: `path: LookupError`, `non_exportable` ("This file type cannot be exported. Use `download`
    instead."), `invalid_export_format`, **`retry_error`** ("The exportable content is not yet
    available. Please retry later.") — export is a *rendering* job; `retry_error` is normal on first
    touch of a large doc. Retry with backoff.
  - The route "only supports exporting files that cannot be downloaded directly and whose
    `ExportResult.file_metadata` has `ExportInfo.export_as` populated." So: **branch on
    `is_downloadable`, never try export on a normal file.**
- **Which types:** Dropbox-native non-downloadable docs — Google Workspace files created/stored via
  Dropbox (`.gdoc`, `.gsheet`, `.gslides`, `.gdraw`), Dropbox Paper (`.paper`) and Paper-backed
  `.docx`-shaped docs. Typical `export_as`/`export_options`: `docx`/`html`/`md`(`markdown`) for
  docs and Paper, `xlsx`/`csv` for sheets, `pptx`/`pdf` for slides. The Stone example is
  `path = "/Homework/math/Prime_Numbers.gsheet"` with `export_as = "xlsx"`. **Do not hardcode the
  format list — read `export_options` per file**; it varies by doc type and changes over time.
- `ListFolderArg.include_non_downloadable_files` defaults to **true**, so these files *do* appear in
  your crawl by default. If you cannot handle export, set it to `false` and they vanish from the
  feed entirely (cleaner than failing downloads) — but note **changing this flag invalidates the
  cursor**, so decide before the first crawl.
- **Content hashing:** non-downloadable files typically have **no `content_hash`** — there are no
  canonical stored bytes to hash. What you get is `ExportMetadata.export_hash` on the exported
  representation, which is *format-dependent* (the `docx` export and the `md` export of the same doc
  have different `export_hash`es) and **only obtainable by performing the export**, i.e. it is not a
  download-free change check. For these files, use **`rev`** as the change signal (it advances when
  the doc is edited) and treat `export_hash` as a post-download dedup key per (id, format). Also
  `paper_revision` gives a monotonic revision for Paper docs.

---

## 7. SHARED FOLDERS / NAMESPACES

Sources: https://developers.dropbox.com/dbx-team-files-guide ,
https://www.dropbox.com/developers/reference/path-root-header-modes ,
`team.stone` (`NamespaceMetadata`, `NamespaceType`, `/team/namespaces/list`),
`files.stone` / `sharing.stone` (`FileSharingInfo`, `FolderSharingInfo`)

### Namespaces

A **namespace** is a distinct file tree with its own id (`SharedFolderId`, a numeric string like
`"84528192421"`). `NamespaceType`: `app_folder`, `shared_folder`, `team_folder`,
`team_member_folder` (a member's home), `team_member_root` (a member's root in a team-space team).
`/team/namespaces/list` returns `NamespaceMetadata {name, namespace_id, namespace_type,
team_member_id?, quota_limit}` and **explicitly warns "Duplicates may occur in the list"** — dedupe by
`namespace_id`.

Two team topologies:
- **Team space** (`has_team_shared_dropbox: true`): one root namespace holds team folders *and*
  member folders. `root_info` = `{".tag":"team", root_namespace_id: "7", home_namespace_id: "1",
  home_path: "/Sarah"}`. Team folders are **not** mounted inside member folders.
- **Legacy team folders** (`has_team_shared_dropbox: false`): team folders are mounted **into each
  member's folder**; `root_namespace_id == home_namespace_id`.

### How one file appears in multiple namespaces

The underlying object lives in exactly one namespace (the shared/team folder). It becomes visible at
multiple *paths* because that namespace is **mounted** into several members' trees. So:

- Crawl member A: `/Team Project/spec.docx`. Crawl member B: `/Team Project/spec.docx`. Crawl the
  team space: `/Team Project/spec.docx`. **Three observations, one document.** The `id:` is the same
  and `sharing_info.parent_shared_folder_id` is the same in all three.
- Same-member duplication also happens: a file inside a shared folder is reachable via the member's
  home namespace path *and* via `Dropbox-API-Path-Root: {".tag":"namespace_id","namespace_id":"<the
  shared folder>"}` at a different relative path.
- Mounted-vs-unmounted: if a member has not mounted a shared folder, its contents have
  `path_lower = null` / `path_display = null` from that member's view. **Your code must tolerate null
  paths.**

### The fields

- `FileSharingInfo` (on files): `read_only: Boolean` (inherited from `SharingInfo`),
  `parent_shared_folder_id: SharedFolderId` (**required** — "ID of shared folder that holds this
  file"), `modified_by: AccountId?` (null if that account was deleted).
- `FolderSharingInfo` (on folders): `read_only`, `parent_shared_folder_id?`,
  `shared_folder_id?` ("If this folder is a shared folder mount point, the ID of the shared folder
  mounted at this location"), `traverse_only: Boolean = false` (folder visible only to traverse; the
  member cannot read *this* folder but can read some descendant), `no_access: Boolean = false`.
- Legacy top-level `Metadata.parent_shared_folder_id` and `FolderMetadata.shared_folder_id` are
  **deprecated** — read them off `sharing_info`.

### Implications: one document or two?

**Use `(namespace, id)` — practically just `id` — as document identity, and treat paths as an
n-to-one attribute.** Concretely:

- **Dedupe key:** `FileMetadata.id`. Never the path. Never `(member, path)`.
- If you crawl per-member, you will ingest each shared file once per member who has it mounted.
  Either (a) crawl **once per namespace** via `/team/namespaces/list` +
  `Dropbox-API-Path-Root: namespace_id` (clean, no duplication, but you must then compute
  who-can-see-what separately from `sharing.read`), or (b) crawl per member and dedupe by `id`,
  accumulating the set of (member, path) sightings as the ACL approximation.
- **Where the mapping is NOT clean:** the same document has *N* valid `path_lower` values, so
  `resolve_path(id)` is inherently one-to-many, and it depends on *whose* token you ask with. And a
  deletion arriving as a path tombstone in member A's feed may mean "A unmounted the folder" rather
  than "the file is gone" — a path-keyed deletion in one namespace is **not** proof the document is
  gone.
- `traverse_only` / `no_access` folders mean you will see folder entries whose children you cannot
  read. Do not treat empty-child as deleted-children.
- Sharing changes (ACL edits, mount/unmount, member add/remove) are **not** reliably in the
  `list_folder` feed at all — the changes guide states these mechanisms "will not indicate changes to
  sharing settings or other metadata". Permissions need their own poll of `/sharing/list_file_members`
  / `/sharing/list_folder_members`, or the team event log (`/team_log/get_events`, scope
  `events.read`).

---

## 8. RATE LIMITS + ERRORS

Sources: https://developers.dropbox.com/error-handling-guide ,
https://developers.dropbox.com/dbx-performance-guide , `auth.stone`

### Model

Rate limits are enforced **per authorization** — i.e. per (app, user) for user-linked tokens, and
**per team** for Business/Team endpoints with a team-linked token. Dropbox does **not publish numeric
per-endpoint quotas**; the contract is "respect 429 + `Retry-After`". Anyone quoting a specific
requests/second number is guessing.

### 429

`RateLimitError { reason: RateLimitReason, retry_after: UInt64 = 1 }` where
`RateLimitReason = too_many_requests | too_many_write_operations`.

- `too_many_requests` — "You are making too many requests in the past few minutes." Volume limiting.
- `too_many_write_operations` — "There are currently too many write operations happening in the
  user's Dropbox." **This is the namespace lock.** Per the performance guide: "Each user's private
  folder, shared folder, and team folder maps to its own namespace. Write operations on a file within
  a namespace first acquire a lock on that namespace and release the lock when the operation has
  completed." A read-only connector will rarely trigger this, but you *can* see it when another
  client (the desktop app, another integration) is hammering the same namespace.

The HTTP response is **429** with a `Retry-After` header (seconds) *and* the `retry_after` field in
the error body. Prefer the header; fall back to `retry_after`; fall back to exponential backoff.

**"Rate limited requests themselves also count towards rate limits"** — a hot retry loop will keep you
banned. This is documented explicitly.

`list_folder` has a route-specific note: concurrent `list_folder`/`list_folder/continue` calls with
the *same parameters* for the *same user* by the *same app* return `RateLimitError`, and the spec asks
you to "hold off the retry until the previous request finishes." → **one in-flight delta call per
(app, user, cursor), enforced by a lock, not by retries.**

### Other error shapes you must handle

| HTTP | Meaning | Action |
|---|---|---|
| 400 | Bad request / malformed header | Bug. Do not retry. |
| 401 | `AuthError`: `invalid_access_token`, `expired_access_token`, `missing_scope` (+ `required_scope`), `user_suspended`, `invalid_select_user`, `invalid_select_admin`, `route_access_denied` | `expired_access_token` → refresh once and retry. `invalid_access_token` → re-auth required, stop. `missing_scope` → config bug, stop. |
| 403 | `AccessError`: `invalid_account_type`, `paper_access_denied`, `team_access_denied`, `no_permission` | Config/plan problem, do not retry. |
| 409 | Endpoint-specific error union (`LookupError.not_found`, `.restricted_content`, `.locked`, `.unsupported_content_type`, `ListFolderContinueError.reset`, `DownloadError.unsupported_file`, `ExportError.retry_error`) | Inspect `.tag`. `reset` → full re-crawl. `retry_error` → backoff+retry. `not_found` → treat as deletion. |
| 422 | Path-root error: `invalid_root` (with new namespace id), `no_permission` | Refresh `root_info`, retry once with corrected header. |
| 429 | rate limit | honour `Retry-After` |
| 5xx | transient | exponential backoff + jitter; the performance/error guides say use backoff, not fast retries |

Error bodies carry a human `error_summary` string plus a machine `error` union — **branch on
`error[".tag"]`, log `error_summary`.**

### Recommended backoff

```
retryable = {429, 500, 502, 503, 504} ∪ {409 with .tag in ("reset" -> resync, "retry_error")}
delay = Retry-After if present
        else min(cap, base * 2**attempt) * uniform(0.5, 1.5)     # base 1s, cap 300s
max_attempts ≈ 8, then park the account and alert
```
Plus: a per-account serialization lock; a global concurrency cap (the performance guide's advice is to
use batch endpoints and bounded parallelism rather than fan-out); and never parallelise across pages
of the same cursor (impossible anyway — pagination is inherently serial).

---

## 9. PYTHON SDK — is `dropbox` the right choice?

Sources: https://pypi.org/project/dropbox/ , https://github.com/dropbox/dropbox-sdk-python (README +
`dropbox/dropbox_client.py` read directly), https://dropbox-sdk-python.readthedocs.io/en/latest/api/dropbox.html ,
https://dropbox.tech/developers/api-server-certificate-changes

**Verdict: yes, use it.** It is generated from the same Stone spec as the HTTP reference, so it never
drifts from the API surface, and it implements the two things that are genuinely annoying to hand-roll
(refresh-token lifecycle, and the `Dropbox-API-Arg` / `Dropbox-API-Result` header dance for
download-style routes).

### Status (checked 2026-08-21)

- **Latest release: `12.2.1` (2026-07-20).** MIT, ~984 stars, not archived, 19 open issues.
- **Actively maintained.** `main` had commits the same day as this research (`Automated Spec Update`
  bot runs every few days; recent human commits: "Add reliable file transfer helpers",
  "Add HTTP range support for file downloads"). Note the release cadence is lumpy — `12.0.2` was
  June 2024 and nothing shipped until `12.1.0` in July 2026.
- **Hard floor: you must be on `>= 12.0.2`.** The README states older versions "stopped working in
  January 2026" due to API server certificate changes. Pin `dropbox>=12.2.1,<13`.
- **Requires Python `>= 3.11`.** 3.10 and older are unsupported.

### Feature coverage for this connector

| Need | SDK support |
|---|---|
| Refresh tokens | `Dropbox(oauth2_refresh_token=..., app_key=..., app_secret=..., scope=[...], oauth2_access_token_expiration=...)`; `check_and_refresh_access_token()` runs before every request; `refresh_access_token()` callable directly. PKCE-authorized tokens work without `app_secret`. |
| One-time bootstrap | `DropboxOAuth2FlowNoRedirect(app_key, app_secret, token_access_type='offline')` → `.start()` / `.finish(code).refresh_token` |
| Team endpoints | `DropboxTeam(...)` with the full `/2/team/*` surface; `.as_user(team_member_id)` and `.as_admin(team_member_id)` each return a plain `Dropbox` clone carrying `Dropbox-API-Select-User` / `Dropbox-API-Select-Admin` |
| Path root | `.with_path_root(dropbox.common.PathRoot.root('7'))` / `.namespace_id('2')` / `.home()`; 422 is decoded into `dropbox.exceptions.PathRootError` |
| Delta | `files_list_folder(...)`, `files_list_folder_continue(cursor)`, `files_list_folder_get_latest_cursor(...)`, `files_list_folder_longpoll(cursor, timeout)` |
| Download / export | `files_download(path)` → `(FileMetadata, requests.Response)`; `files_download_to_file`; `files_export(path, export_format=None)` → `(ExportResult, Response)`; new-ish HTTP range support for downloads |
| Content hash | `auto_content_hash=True` by default (used on **uploads**); you still compute hashes yourself for comparison |
| Typed errors | `dropbox.exceptions.ApiError` (with `.error` = the decoded Stone union — `isinstance(e.error, ListFolderContinueError)` and `e.error.is_reset()`), `AuthError`, `RateLimitError`, `PathRootError`, `InternalServerError`, `BadInputError`, `HttpError` |

### Notable gotchas (read from the source, not the docs)

1. **`max_retries_on_rate_limit=None` is the default and means "retry forever."** The retry loop
   sleeps `retry_after` (or `2**attempt * random()`) **in the calling thread**, with no cap. A daemon
   can silently wedge a worker for hours. **Set `max_retries_on_rate_limit=0` and do your own
   backoff**, or at minimum a small integer.
2. **`max_retries_on_error=4` silently retries all 5xx** — including on `list_folder/continue`, where
   the spec asks you *not* to have overlapping calls. Fine because it's serial, but it means a call
   you think took 2s can take 30s.
3. **Token expiry uses naive `datetime.utcnow()`.** If you persist `oauth2_access_token_expiration`,
   store and pass a **naive UTC** datetime, or the comparison raises/misbehaves.
4. **`refresh_access_token()` mutates the client in place and gives you no hook to persist the new
   access token.** If you want to cache it across restarts, read `client._oauth2_access_token` /
   `_oauth2_access_token_expiration` (private) or just accept one refresh round-trip per process.
5. **403 / 404 / 409 are deliberately *not* raised by `raise_dropbox_error_for_resp`** — they are
   converted to `ApiError` further up. Catch `ApiError` and switch on `e.error`, not on status codes.
6. **`files_download` returns a streaming `requests.Response`; you must consume/close it.** Use
   `with` or `files_download_to_file`. Leaked responses exhaust the connection pool.
7. **Non-ASCII in args**: the SDK handles `Dropbox-API-Arg` escaping. If you drop to raw HTTP you must
   JSON-escape `0x7F` and **all non-ASCII** as `\uXXXX` (`json.dumps` default `ensure_ascii=True`
   does it) — otherwise you get "HTTP header Dropbox-API-Arg: could not decode input as JSON".
   See https://www.dropbox.com/developers/reference/json-encoding .
8. **`Dropbox` objects are not documented as thread-safe** and share a `requests.Session`. Practical
   approach: one client per worker, or share the session explicitly via `create_session()` and give
   each thread its own client via `.clone()`.
9. `timeout=100` is per-packet, and **longpoll needs `timeout_arg + 90` seconds of headroom** — pass a
   dedicated client with a larger `timeout` for the longpoll call, or it will die on the jitter.

### When to prefer raw HTTP

Only for: (a) the longpoll call, where you want precise control over connection timeouts and the
no-auth requirement, and no retry magic; (b) `httpx`/`aiohttp`-based **async** connectors — the SDK is
sync-only, and an async sync-engine wrapping it means a thread pool; (c) if you need to stream
downloads with your own connection budget/backpressure. Otherwise the SDK is a strict win.

---

## 10. GOTCHAS THAT BITE INCREMENTAL-SYNC BUILDERS

Sources: `files.stone` doc-comments; https://developers.dropbox.com/dbx-file-access-guide ;
https://www.dropbox.com/developers/reference/json-encoding ;
https://developers.dropbox.com/detecting-changes-guide ;
https://developers.dropbox.com/dbx-performance-guide

1. **`DeletedMetadata` has no `id` and no type tag.** (§3) You need a `path_lower -> (id, kind)`
   index, and folder tombstones must cascade. This is the single biggest design constraint.
2. **Paths are case-insensitive but case-preserving.** `path_lower` is the only safe key.
   `path_display` is "for display purposes only" and the spec warns "in rare instances the casing
   will not correctly match the user's filesystem."
3. **Case-only renames are invisible in the delta stream** — "Changes to only the casing of paths
   won't be returned by `list_folder/continue`." Your `path_display` drifts permanently.
4. **`path_lower` / `path_display` can be `null`** — "if the file or folder is not mounted." Any code
   doing `entry.path_lower.startswith(...)` will crash on unmounted shared folders.
5. **Unicode normalization**: Dropbox normalizes filenames (NFC-ish) server-side and comparison is
   case-folded. A name you upload as NFD may come back NFC. **Never compare a locally-derived name to
   `path_lower` with `==` without normalizing** (`unicodedata.normalize('NFC', s).lower()`), and never
   assume your local filesystem (macOS = NFD) round-trips.
6. **Delete-then-recreate at the same path yields a NEW `id`.** So "same path + same content_hash +
   different id" is a legitimate state. If your document identity is the Dropbox id, this looks like
   delete + create, which is correct — but if you also key on path you will produce a conflict.
   Conversely, restoring a deleted file via `/files/restore` also mints a new `rev` (and can mint a
   new `id`).
7. **Byte-identical re-upload changes `rev` but not `content_hash`.** Use `content_hash` to skip the
   download, `rev` to detect that *something* happened. Never use `client_modified` — the spec says
   it is client-supplied and unverified, explicitly "not, for example, to determine if a file has
   changed."
8. **`server_modified` is not monotonic across a namespace** and is not a usable watermark. Cursors
   are the only correct watermark.
9. **Changing any `ListFolderArg` field invalidates your cursor.** Decide `recursive`,
   `include_deleted`, `include_mounted_folders`, `include_non_downloadable_files`,
   `include_has_explicit_shared_members`, `include_restorable_info` **before** the first crawl.
   Changing your mind later = full re-crawl for every account.
10. **`recursive=true` on huge trees is explicitly warned against in the spec** ("performance issues
    or errors"); the documented workaround is `recursive=false` + per-folder traversal. Budget for
    both code paths, plus `limit<=2000` (and the returned count can exceed `limit` slightly).
11. **Never run two `list_folder`/`continue` calls with the same params for the same user
    concurrently** — documented to return `RateLimitError`, and the spec asks you to wait for the
    in-flight one rather than retry.
12. **Longpoll: no `Authorization` header, different host (`notify.dropboxapi.com`), and up to +90s
    jitter beyond your `timeout`.** Honour the `backoff` field.
13. **Webhooks carry no file data and only account ids**, are debounced, duplicated, must be acked in
    <10s, and get **disabled** on a sustained error rate. Ack immediately, enqueue the crawl.
14. **Sharing/permission changes are not in the file change feed at all.** Poll `sharing.*` or the
    team event log separately.
15. **Non-downloadable files (`is_downloadable=false`) fail `/files/download`** with
    `unsupported_file`, have no `content_hash`, and `/files/export` can legitimately return
    `retry_error` ("exportable content is not yet available"). Read `export_options` per file; do not
    hardcode formats.
16. **`Dropbox-API-Arg` must be pure ASCII** with `\uXXXX` escapes for `0x7F` and all non-ASCII, and
    download responses put the metadata JSON in the **`Dropbox-API-Result` response header** — which
    means a long filename can blow a proxy's header size limit.
17. **Team space requires `Dropbox-API-Path-Root`; without it you silently see only the member
    folder.** And `{".tag":"root", ...}` throws 422 `invalid_root` when the user's root namespace
    changes (team migration) — handle it, refresh `root_info`, retry.
18. **The same file appears in multiple namespaces / member views.** Dedupe on `id`; expect
    one-to-many `resolve_path`.
19. **`traverse_only` / `no_access` folders** appear with unreadable children. Empty ≠ deleted.
20. **Size limits**: `/files/upload` is capped at 150 MB (irrelevant for read-only), but downloads of
    very large files need streaming + resumable range requests (the SDK gained HTTP range support in
    Aug 2026). Individual file size is effectively bounded by the account plan, not the API.
21. **File locks** (`file_lock_info`) do not block reads but `LookupError.locked` can surface on some
    routes. `restricted_content` (legal/DMCA) and `unsupported_content_type` are permanent per-file
    failures — quarantine, do not retry forever.
22. **`media_info` is never populated by `list_folder`/`continue`** since 2019-12-02. If you want it,
    a separate `get_metadata` per file — usually not worth it.
23. **Shared folder rename** has been reported to emit both a new and a deleted entry plus extra churn
    beyond the simple pair.

---

## 11. PYTHON CODE SKETCHES

### (a) Auth with a refresh token

```python
import os, datetime as dt
import dropbox
from dropbox import DropboxTeam
from dropbox.common import PathRoot

SCOPES = ["account_info.read", "files.metadata.read", "files.content.read", "sharing.read"]

def make_client() -> dropbox.Dropbox:
    return dropbox.Dropbox(
        oauth2_refresh_token=os.environ["DBX_REFRESH_TOKEN"],
        app_key=os.environ["DBX_APP_KEY"],
        app_secret=os.environ["DBX_APP_SECRET"],
        scope=SCOPES,                    # down-scope the refreshed access token
        max_retries_on_rate_limit=0,     # IMPORTANT: default None == retry forever, in-thread
        max_retries_on_error=2,
        timeout=60,
        user_agent="MyConnector/1.0",
    )

# One-time bootstrap (run interactively once, store the refresh token in a secret store):
def bootstrap():
    flow = dropbox.DropboxOAuth2FlowNoRedirect(
        os.environ["DBX_APP_KEY"], os.environ["DBX_APP_SECRET"],
        token_access_type="offline", scope=SCOPES,
    )
    print(flow.start())
    result = flow.finish(input("code: ").strip())
    return result.refresh_token          # never expires unless revoked/unlinked

# Team variant: re-root into the team space, or impersonate.
def team_client_for_root() -> dropbox.Dropbox:
    team = DropboxTeam(oauth2_refresh_token=..., app_key=..., app_secret=...,
                       scope=["team_data.member", "members.read",
                              "files.metadata.read", "files.content.read"])
    admin_id = team.team_members_list_v2().members[0].profile.team_member_id  # pick a real admin
    dbx = team.as_admin(admin_id)                       # Dropbox-API-Select-Admin
    root_ns = dbx.users_get_current_account().root_info.root_namespace_id
    return dbx.with_path_root(PathRoot.root(root_ns))   # Dropbox-API-Path-Root
```

### (b) Initial full crawl

```python
from dropbox.exceptions import ApiError, RateLimitError
from dropbox.files import FileMetadata, FolderMetadata, DeletedMetadata

LIST_ARGS = dict(recursive=True, include_deleted=False,
                 include_mounted_folders=True, include_non_downloadable_files=True,
                 limit=2000)
# NOTE: these args are baked into the cursor. Changing any of them later forces a full re-crawl.

def full_crawl(dbx, root=""):
    """Yields (entries_page, cursor). Caller commits the final cursor atomically with the snapshot."""
    res = with_backoff(lambda: dbx.files_list_folder(root, **LIST_ARGS))
    while True:
        yield res.entries, res.cursor
        if not res.has_more:
            return
        res = with_backoff(lambda: dbx.files_list_folder_continue(res.cursor))

def index_snapshot(dbx):
    by_id, by_path = {}, {}
    final_cursor = None
    for entries, cursor in full_crawl(dbx):
        for e in entries:
            if isinstance(e, (FileMetadata, FolderMetadata)):
                kind = "file" if isinstance(e, FileMetadata) else "folder"
                by_id[e.id] = e
                if e.path_lower:                      # may be None when unmounted!
                    by_path[e.path_lower] = (e.id, kind)
        final_cursor = cursor
    return by_id, by_path, final_cursor
```

### (c) Incremental delta loop with cursor persistence

```python
import random, time
from dataclasses import dataclass, field

def with_backoff(call, attempts=8):
    for i in range(attempts):
        try:
            return call()
        except RateLimitError as e:
            time.sleep((e.backoff or 1) * random.uniform(1.0, 1.5))
        except dropbox.exceptions.InternalServerError:
            time.sleep(min(300, 2 ** i) * random.uniform(0.5, 1.5))
    raise RuntimeError("exhausted retries")

@dataclass
class ChangeBatch:
    observations: list = field(default_factory=list)  # FileMetadata / FolderMetadata
    deletions: list = field(default_factory=list)     # resolved object ids
    cursor: str = ""
    is_full_snapshot: bool = False

def list_changes(dbx, store, account_key):
    """store: your durable state. MUST hold {cursor, path_lower -> (id, kind)}."""
    cursor = store.get_cursor(account_key)
    if cursor is None:
        by_id, by_path, cur = index_snapshot(dbx)
        store.replace_index(account_key, by_path)
        store.set_cursor(account_key, cur)
        return ChangeBatch(list(by_id.values()), [], cur, is_full_snapshot=True)

    # Drain ALL pages before resolving, so a delete+add move pair is never split.
    entries, has_more = [], True
    try:
        while has_more:
            res = with_backoff(lambda: dbx.files_list_folder_continue(cursor))
            entries += res.entries
            cursor, has_more = res.cursor, res.has_more
    except ApiError as e:
        if e.error.is_reset():                 # 409 reset -> cursor dead
            by_id, by_path, cur = index_snapshot(dbx)
            store.replace_index(account_key, by_path)
            store.set_cursor(account_key, cur)
            # Caller must treat this as authoritative: anything absent is deleted.
            return ChangeBatch(list(by_id.values()), [], cur, is_full_snapshot=True)
        raise

    live, tombstoned = {}, []
    for e in entries:
        if isinstance(e, DeletedMetadata):
            tombstoned.append(e.path_lower)
        else:
            live[e.id] = e

    deletions = []
    for path in tombstoned:
        if path is None:
            continue
        hit = store.lookup_path(account_key, path)      # -> (id, kind) or None
        if hit is None:
            continue                                    # never knew about it; ignore (spec says so)
        oid, kind = hit
        if oid in live:
            continue                                    # MOVE/RENAME, not a deletion
        if kind == "folder":
            # Folder tombstone: cascade. Descendants get no entries of their own.
            for child_path, (child_id, _) in store.children_of(account_key, path):
                if child_id not in live:
                    deletions.append(child_id)
            deletions.append(oid)
        else:
            deletions.append(oid)

    # Rebuild the path index from this batch: removals first, then re-adds at new paths.
    store.apply(account_key, removed_paths=tombstoned, added=live.values())
    store.set_cursor(account_key, cursor)               # commit cursor LAST, atomically with state
    return ChangeBatch(list(live.values()), deletions, cursor, is_full_snapshot=False)
```

### (d) Longpoll

```python
import requests, json

def longpoll(cursor, timeout=480):
    """Separate raw call: notify host, NO Authorization header, read timeout must cover +90s jitter."""
    r = requests.post(
        "https://notify.dropboxapi.com/2/files/list_folder/longpoll",
        headers={"Content-Type": "application/json"},   # deliberately no auth
        data=json.dumps({"cursor": cursor, "timeout": timeout}),
        timeout=timeout + 90 + 30,
    )
    if r.status_code == 409:                            # {".tag":"reset"}
        return {"reset": True}
    r.raise_for_status()
    return r.json()                                     # {"changes": bool, "backoff": int?}

def watch(dbx, store, key):
    while True:
        cursor = store.get_cursor(key)
        res = longpoll(cursor)
        if res.get("reset"):
            store.set_cursor(key, None)                 # force resync on next list_changes
            continue
        if res.get("backoff"):
            time.sleep(res["backoff"])                  # mandatory, server-directed
        if res.get("changes"):
            batch = list_changes(dbx, store, key)
            handle(batch)
```

Equivalent via the SDK (use a client with an enlarged timeout):
`dbx.clone(timeout=600).files_list_folder_longpoll(cursor, timeout=480)` → `ListFolderLongpollResult`.

---

## 12. MAPPING: Dropbox -> connector interface

### `capabilities`

| Capability | Dropbox | Clean? |
|---|---|---|
| `stable_object_id` | `FileMetadata.id` / `FolderMetadata.id` (`id:...`). Stable across rename **and** move within a namespace; usable directly as a path argument. | **Partially.** New id on delete+restore, delete+recreate, copy, and cross-namespace moves. **`DeletedMetadata` carries no id at all**, so the delete half of the feed is path-keyed — the connector must own a `path_lower -> id` index to satisfy this capability. Declare `stable_object_id = True` but document the reset/recreate caveat. |
| `change_feed` | `/files/list_folder` cursor + `/list_folder/continue`; push via `/list_folder/longpoll` or app webhooks. | **Yes**, with two dents: (1) `reset` forces a full snapshot, so the feed is "mostly incremental"; (2) the feed covers **file content and path changes only** — sharing/permission changes are *not* in it, so `get_permissions` needs its own poll. |
| `hash_without_download` | `FileMetadata.content_hash` = SHA-256 over SHA-256 of 4 MiB blocks; locally reproducible. | **Yes for normal files.** **No for non-downloadable files** (Google Docs / Paper): `content_hash` is absent and the only hash (`ExportMetadata.export_hash`) requires actually exporting, and is format-dependent. For those, fall back to `rev` (and `paper_revision`) as the version key. |
| `permissions` | `FileSharingInfo.read_only` + `parent_shared_folder_id`; `FolderSharingInfo.read_only/traverse_only/no_access`; real ACLs from `/sharing/list_file_members`, `/sharing/list_folder_members`; team topology from `/team/namespaces/list` + `/team/members/list_v2`. | **Not clean.** Effective permissions are a join across namespace membership, group membership, explicit file members, and team-space policy. Nothing in the file change feed tells you they changed. Requires `sharing.read` (+ team scopes) and a separate reconciliation cadence, or the team event log. |

### `list_changes(cursor) -> ChangeBatch(observations, deletions, cursor, is_full_snapshot)`

| Connector concept | Dropbox |
|---|---|
| `cursor` | `ListFolderCursor` (opaque string). **Encodes the original `ListFolderArg`** — freeze your list args at v1 of the connector. Persist per (account, path_root). |
| `cursor is None` | `/files/list_folder(path, recursive=True, ...)` → paginate to `has_more=false` → `is_full_snapshot=True`. |
| `observations` | `FileMetadata` / `FolderMetadata` entries. |
| `deletions` | `DeletedMetadata` entries — **paths, not ids.** Must be resolved through the connector's own path index, and folder tombstones must be cascaded to descendants. |
| `is_full_snapshot` | `True` on first crawl and on `ListFolderContinueError.reset` (HTTP 409). **This flag is load-bearing for Dropbox** — reset is the only way to learn about deletions that occurred while the cursor was dead. |
| batch boundaries | `has_more` pagination. **Drain all pages before resolving deletions**, otherwise a move's delete/add pair can straddle a commit and emit a false deletion. |
| **NOT CLEAN** | A move = `deleted(old path)` + `file(new path, same id)`. There is no "moved" event and no `previous_path`. The join is only possible with connector-side state. A **folder** rename emits **no descendant entries** — the connector must rewrite the whole subtree's paths itself. Case-only renames emit **nothing at all**. |

### Per-object operations

| Connector op | Dropbox | Clean? |
|---|---|---|
| `get_object(id)` | `/files/get_metadata` with `path="id:..."`. Scope `files.metadata.read`. | Yes. Root folder is unsupported (`"Metadata for the root folder is unsupported"`). |
| `get_content(id)` | `/files/download` `path="id:..."` (`files.content.read`, `content` host, metadata in the `Dropbox-API-Result` header). | **Two-branch.** If `is_downloadable=false` you must call `/files/export` with an `export_format` chosen from `export_info.export_options`, and be ready for `retry_error`. Folders have no content (use `/files/download_zip` only if you really want that). |
| `get_metadata(id)` | `/files/get_metadata(path="id:...", include_has_explicit_shared_members=..., include_property_groups=...)` | Yes. Note `media_info` requires this call — it is never in the delta feed. |
| `get_permissions(id)` | `sharing_info` on the metadata (coarse `read_only`), plus `/sharing/list_file_members(file="id:...")` or `/sharing/list_folder_members(shared_folder_id=...)`; team-wide picture needs `/team/namespaces/list` + `/team/members/list_v2`. | **NOT CLEAN.** Separate API family, separate scope (`sharing.read`), separate pagination, no change feed, and inherited-vs-explicit membership must be assembled by you. Files inherit from `parent_shared_folder_id` unless they have explicit members (`has_explicit_shared_members`). |
| `resolve_path(id)` | `get_metadata(id).path_display` / `.path_lower`. | **NOT CLEAN — inherently one-to-many.** The returned path is relative to the caller's path root, so it differs per member token and per `Dropbox-API-Path-Root`. It is `None` for unmounted content. A single document in a shared/team folder has a valid path in every namespace that mounts it. If your interface promises one canonical path, define it explicitly as `(namespace_id, path_lower)` and record the namespace, e.g. via `ns:<namespace_id>/<relative path>`. |

### Summary of the four places the mapping breaks

1. **Deletions are path-identified, not id-identified** (`DeletedMetadata` has no `id`, no type). The
   connector *must* maintain a durable path→id index; the change feed alone is insufficient.
2. **Moves/renames are delete+add**, folder renames are silent for descendants, case-only renames are
   entirely invisible.
3. **`resolve_path` is one-to-many** because of namespaces/mounts, and path is caller-relative.
4. **Permissions are outside the change feed** — no incremental permission sync exists; you poll, or
   you use the team event log.

Second-order: `hash_without_download` is false for Google Docs / Paper, and `is_full_snapshot` is not
optional — cursor `reset` makes periodic full re-crawls a permanent part of the design.

---

## Appendix: confidence / provenance

**Directly verified in official sources (Stone spec = generator input for the HTTP reference, or a
developer guide page):** all field lists in §3, all `ListFolderArg` fields, longpoll `timeout` 30–480 +
90s jitter + `noauth` + `notify` host, `backoff` field, `ListFolderContinueError.reset`,
`DeletedMetadata` having no `id`, all scope names (from route `scope` attrs), content-hash algorithm,
`ExportInfo`/`ExportMetadata`/`ExportError` incl. `retry_error`, `RateLimitError`/`RateLimitReason`/
`retry_after`, `AuthError` members, path-root modes + 422 `invalid_root`/`no_permission`, webhook
challenge/signature/payload/10s/35-errors-in-10-min, namespace types, `Dropbox-API-Arg` escaping rule,
SDK constructor args and `as_user`/`as_admin`/`with_path_root` (read from `dropbox_client.py` on
`main`), SDK version/maintenance/Python floor.

**Community/support-sourced (Dropbox staff answers on forum.dropbox.com), not in the reference:** the
exact delete+add shape of a move/rename and the "by design" reason `DeletedMetadata` lacks an id;
cursor "long-lived but may expire" with no TTL; the 409 `reset` HTTP status.

**Inferred / not stated verbatim in official docs — verify empirically against a real account before
depending on it:** the specific `export_options` values per doc type (read them per file instead);
`id` behaviour on cross-namespace moves and on delete+restore; Unicode NFC normalization specifics;
`rev` changing on byte-identical re-upload. Each of these is cheap to confirm with a scratch account
and worth doing before the sync engine is written.
