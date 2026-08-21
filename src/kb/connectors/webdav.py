"""WebDAV connector — Nextcloud, ownCloud, and generic servers.

Capability shape, and why it is the interesting one:

    stable_object_id     ✓ on Nextcloud/ownCloud (`oc:fileid`), ✗ generic
    change_feed          ✗ — PROPFIND has no "what changed since" mechanism
    hash_without_download ✗ — no usable content hash in listing metadata
    permissions          ✗ — `oc:permissions` reports the caller's own rights,
                             which is not an ACL
    addressable_by_id    ✗ — WebDAV locates resources by path only

So identity is *exact* (a rename or move is a fact, not a guess) while change
detection is *expensive* (every pass re-lists the tree, and confirming a change
means reading the file). That combination is why the inspector states the two
behaviours separately rather than collapsing them to a tier number.

On `oc:checksums`: Nextcloud may report SHA1/MD5/ADLER32. We deliberately do
not use them as `content_hash` — the registry deduplicates on SHA-256, and
mixing algorithms in one content-address space would silently break that. ETag
answers "did it change"; SHA-256 over the bytes answers "is it the same file as
that other one".
"""

from __future__ import annotations

import posixpath
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Iterator
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

from kb.credentials import CredentialRef
from kb.events import (
    Capabilities,
    ChangeBatch,
    CheckResult,
    Enumeration,
    SourceObservation,
)

DAV = "DAV:"
OC = "http://owncloud.org/ns"
NS = {"d": DAV, "oc": OC}

#: Flavors whose servers issue a durable per-object id over DAV.
#:
#: Nextcloud/ownCloud expose `oc:fileid`, which survives rename and move —
#: but only for changes made *through* the server. An out-of-band rename on an
#: external-storage mount is seen as delete + create, and Nextcloud's own admin
#: manual calls the resulting metadata loss "unavoidable". That is precisely the
#: case this platform exists to absorb.
#:
#: OpenCloud/oCIS also expose `oc:fileid`, but the id embeds the space
#: (`storageid$spaceid!opaqueid`) and cross-space MOVE is refused outright by
#: both storage drivers — the web UI silently downgrades it to COPY without
#: removing the source. So an id is durable *within* a space and mints afresh
#: across one. Hash pairing in the identity engine covers that boundary, which
#: is why it runs for every provider rather than only for tier 3.
ID_BEARING_FLAVORS = frozenset({"nextcloud", "owncloud", "opencloud"})

#: Flavors whose collection etag changes when any descendant changes.
#:
#: Nextcloud's admin manual describes the mechanism its own desktop client
#: depends on: "when a file changes, the etag of every parent folder up to the
#: root must also change, giving the client a trail to follow down to the
#: changed file." That trail is what lets us skip provably-unchanged subtrees
#: and reduce a full walk to a changed-subtree walk.
#:
#: The same manual states the limit, and it is why a skipped walk reports
#: PARTIAL rather than COMPLETE: for content on an external-storage mount,
#: "no etag is updated" when a change is made outside Nextcloud. An unchanged
#: marker there proves nothing, so absence must never imply deletion.
PROPAGATING_FLAVORS = frozenset({"nextcloud", "owncloud", "opencloud"})

#: Where the folder-etag memo lives inside the opaque cursor. Reusing the
#: cursor rather than inventing a state store keeps the connector contract at
#: six methods: the platform already persists this dict and hands it back.
COLLECTION_ETAGS = "collection_etags"

#: Nextcloud/ownCloud serve files under /remote.php/dav/files/<user>/…;
#: OpenCloud and oCIS use a spaces endpoint, /dav/spaces/<spaceid>/…. The
#: connector does not construct these — `base_url` is given verbatim — but the
#: distinction matters when configuring a source, so it is recorded here.
FLAVOR_ENDPOINT_HINTS = {
    "nextcloud": "/remote.php/dav/files/<user>/",
    "owncloud": "/remote.php/dav/files/<user>/",
    "opencloud": "/dav/spaces/<spaceid>/",
    "generic": "<server-defined>",
}

PROPFIND_BODY = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">
  <d:prop>
    <d:resourcetype/>
    <d:getcontentlength/>
    <d:getcontenttype/>
    <d:getlastmodified/>
    <d:getetag/>
    <oc:fileid/>
    <oc:permissions/>
    <oc:spaceid/>
    <oc:file-parent/>
  </d:prop>
</d:propfind>
"""


class WebDavError(RuntimeError):
    pass


def _text(prop: ElementTree.Element | None, path: str) -> str | None:
    if prop is None:
        return None
    node = prop.find(path, NS)
    if node is None or node.text is None:
        return None
    value = node.text.strip()
    return value or None


def _parse_datetime(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None


class WebDavConnector:
    """Read-only recursive scan of a WebDAV collection.

    Traverses with `Depth: 1` per collection rather than `Depth: infinity`,
    which many servers — Nextcloud included — refuse or throttle.
    """

    kind = "webdav"

    def __init__(
        self,
        base_url: str,
        *,
        username: str | None = None,
        password: str | None = None,
        root_path: str = "/",
        flavor: str = "nextcloud",
        verify: bool = True,
        timeout: float = 30.0,
        client: Any | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.root_path = "/" + root_path.strip("/") if root_path.strip("/") else "/"
        self.flavor = flavor
        self._base_path = urlsplit(self.base_url).path.rstrip("/")

        if client is not None:
            self._client = client
        else:
            import httpx

            self._client = httpx.Client(
                auth=(username, password) if username is not None else None,
                timeout=timeout,
                verify=verify,
                follow_redirects=True,
                headers={"User-Agent": "kb-document-indexer/0.1"},
            )

    @classmethod
    def from_config(
        cls, config: dict[str, Any], store: Any | None = None
    ) -> WebDavConnector:
        """Build from stored source configuration, resolving secret references.

        `store` backs the `store:` credential scheme — the one that can be set
        from the UI. `env:` and `file:` need nothing.
        """
        base_url = config.get("base_url")
        if not base_url:
            raise WebDavError("webdav source needs a base_url")

        password = None
        ref_value = config.get("password_ref") or config.get("app_password_ref")
        if ref_value:
            ref = CredentialRef.parse(ref_value)
            if ref is None:
                raise WebDavError(f"malformed credential reference {ref_value!r}")
            password = ref.resolve(store)
            if password is None:
                raise WebDavError(
                    f"credential {ref} is not set — export it before scanning"
                )

        return cls(
            base_url=base_url,
            username=config.get("username"),
            password=password,
            root_path=config.get("root_path", "/"),
            flavor=config.get("flavor", "nextcloud"),
            verify=config.get("verify_tls", True),
        )

    # -- capabilities -----------------------------------------------------

    @property
    def capabilities(self) -> Capabilities:
        return Capabilities(
            # Nextcloud/ownCloud issue oc:fileid, which survives rename and
            # move. A generic server gives us nothing, so identity falls back
            # to content-hash pairing.
            stable_object_id=self.flavor in ID_BEARING_FLAVORS,
            # Only claimed for servers whose own clients rely on it. A generic
            # WebDAV server need not return a collection etag at all, and RFC
            # 4918 does not require one to reflect descendants.
            propagating_collection_marker=self.flavor in PROPAGATING_FLAVORS,
            change_feed=False,
            hash_without_download=False,
            permissions=False,
            addressable_by_id=False,
        )

    # -- HTTP -------------------------------------------------------------

    def _url(self, path: str) -> str:
        from urllib.parse import quote

        rel = path.lstrip("/")
        return f"{self.base_url}/{quote(rel)}" if rel else self.base_url + "/"

    def _propfind(self, path: str, depth: str = "1") -> list[dict[str, Any]]:
        response = self._client.request(
            "PROPFIND",
            self._url(path),
            content=PROPFIND_BODY.encode(),
            headers={"Depth": depth, "Content-Type": 'application/xml; charset="utf-8"'},
        )
        if response.status_code == 404:
            return []
        if response.status_code == 401:
            raise WebDavError(
                "authentication failed — check the username and the app password reference"
            )
        if response.status_code != 207:
            raise WebDavError(
                f"PROPFIND {path!r} returned {response.status_code}, expected 207 Multi-Status"
            )
        return list(self._parse(response.content))

    def _parse(self, payload: bytes) -> Iterator[dict[str, Any]]:
        try:
            root = ElementTree.fromstring(payload)
        except ElementTree.ParseError as exc:
            raise WebDavError(f"malformed PROPFIND response: {exc}") from exc

        for entry in root.findall("d:response", NS):
            href = _text(entry, "d:href")
            if href is None:
                continue

            # Take the first propstat carrying a 200; servers split properties
            # they could not supply into a second 404 propstat.
            prop = None
            for propstat in entry.findall("d:propstat", NS):
                status = _text(propstat, "d:status") or ""
                if " 200 " in status:
                    prop = propstat.find("d:prop", NS)
                    break
            if prop is None:
                continue

            decoded = unquote(urlsplit(href).path)
            if self._base_path and decoded.startswith(self._base_path):
                decoded = decoded[len(self._base_path) :]
            decoded = "/" + decoded.strip("/")

            is_dir = prop.find("d:resourcetype/d:collection", NS) is not None
            etag = _text(prop, "d:getetag")
            size = _text(prop, "d:getcontentlength")

            yield {
                "path": decoded,
                "is_dir": is_dir,
                "etag": etag.strip('"') if etag else None,
                "size": int(size) if size and size.isdigit() else None,
                "mime_type": _text(prop, "d:getcontenttype"),
                "modified_at": _parse_datetime(_text(prop, "d:getlastmodified")),
                "fileid": _text(prop, "oc:fileid"),
                # OpenCloud/oCIS only. `space` records the container an id is
                # scoped to; `parent` is the id-linked tree, which is what makes
                # a folder rename resolvable without re-listing descendants.
                "space": _text(prop, "oc:spaceid"),
                "parent": _text(prop, "oc:file-parent"),
                "permissions": _text(prop, "oc:permissions"),
            }

    # -- connector interface ----------------------------------------------

    def check(self) -> CheckResult:
        """One PROPFIND against the root. Never walks the tree."""
        try:
            entries = self._propfind(self.root_path, depth="1")
        except WebDavError as exc:
            return CheckResult(
                ok=False,
                summary=str(exc),
                detail={"base_url": self.base_url, "root_path": self.root_path},
            )
        except Exception as exc:  # transport, TLS, DNS — all report the same way
            return CheckResult(
                ok=False,
                summary=f"could not reach {self.base_url}: {exc.__class__.__name__}: {exc}",
                detail={"base_url": self.base_url, "root_path": self.root_path},
            )

        children = [e for e in entries if e["path"].rstrip("/") != self.root_path.rstrip("/")]
        with_ids = [e for e in children if e["fileid"]]
        collection_etags = [
            e for e in children if e["is_dir"] and e["etag"]
        ]
        caps = self.capabilities

        # The flavor is a promise about the server. If it turns out to be wrong,
        # say so here rather than failing mid-scan.
        warning = None
        if caps.stable_object_id and children and not with_ids:
            warning = (
                f"flavor={self.flavor!r} expects oc:fileid but the server returned "
                'none — use flavor="generic" so identity falls back to content hashing'
            )

        parts = [f"connected — {len(children)} entr{'y' if len(children) == 1 else 'ies'} at {self.root_path}"]
        if with_ids:
            parts.append("file ids present")
        if caps.propagating_collection_marker and collection_etags:
            parts.append("collection etags present (incremental scans available)")
        if warning:
            parts.append(f"warning: {warning}")

        return CheckResult(
            ok=warning is None,
            summary="; ".join(parts),
            detail={
                "base_url": self.base_url,
                "root_path": self.root_path,
                "flavor": self.flavor,
                "entries": len(children),
                "with_file_ids": len(with_ids),
                "collection_etags": len(collection_etags),
                "warning": warning,
            },
            capabilities=caps,
        )

    def list_changes(self, cursor: dict[str, Any] | None = None) -> ChangeBatch:
        """Walk the tree, skipping subtrees the server says are unchanged.

        PROPFIND has no change feed, so there is no cursor in the usual sense.
        What Nextcloud-family servers do offer is a propagating collection etag,
        and following that trail turns a full walk into a changed-subtree walk.
        Where nothing can be skipped this degrades cleanly to a full snapshot.
        """
        state = dict(cursor or {})
        previous: dict[str, str] = state.get(COLLECTION_ETAGS) or {}
        propagates = self.capabilities.propagating_collection_marker

        # One request for an unchanged tree: if the root marker still matches,
        # every descendant is unchanged and there is nothing to enumerate.
        if propagates and previous.get(self.root_path):
            root = self._propfind(self.root_path, depth="0")
            root_etag = root[0]["etag"] if root else None
            if root_etag and root_etag == previous[self.root_path]:
                return ChangeBatch(
                    observations=[],
                    deletions=[],
                    cursor=state,
                    # We looked at exactly one collection marker and learned
                    # that nothing changed. We enumerated nothing, so absence
                    # is evidence of nothing.
                    enumeration=Enumeration.PARTIAL,
                    scopes=[],
                )

        observations: list[SourceObservation] = []
        # Carry the previous memo forward, so a subtree we skip this pass keeps
        # its recorded etag and can be skipped again next pass.
        etags: dict[str, str] = dict(previous)
        walked: list[str] = []
        skipped = 0
        queue = [self.root_path]
        seen: set[str] = set()
        wants_ids = self.capabilities.stable_object_id
        missing_ids = 0

        while queue:
            current = queue.pop(0)
            if current in seen:
                continue
            seen.add(current)
            walked.append(current)

            for entry in self._propfind(current):
                path = entry["path"]
                if path.rstrip("/") == current.rstrip("/"):
                    # The collection describing itself: record its own marker.
                    if entry["etag"]:
                        etags[current] = entry["etag"]
                    continue

                if entry["is_dir"]:
                    if entry["etag"]:
                        etags[path] = entry["etag"]
                    unchanged = (
                        propagates
                        and entry["etag"]
                        and previous.get(path) == entry["etag"]
                    )
                    if unchanged:
                        skipped += 1
                    else:
                        queue.append(path)

                if wants_ids and entry["fileid"] is None:
                    missing_ids += 1

                observations.append(
                    SourceObservation(
                        path=path,
                        name=posixpath.basename(path.rstrip("/")),
                        source_object_id=entry["fileid"],
                        is_dir=entry["is_dir"],
                        size=entry["size"],
                        mime_type=entry["mime_type"],
                        modified_at=entry["modified_at"],
                        etag=entry["etag"],
                        content_hash=None,        # not available without reading
                        extra={"permissions": entry["permissions"]} if entry["permissions"] else {},
                    )
                )

        if wants_ids and missing_ids and missing_ids == len(observations):
            # Claiming stable ids we do not have would send the identity engine
            # down the exact-lookup path with nothing to look up.
            raise WebDavError(
                f"flavor={self.flavor!r} promises oc:fileid but the server returned none. "
                'Set flavor="generic" so identity falls back to content hashing.'
            )

        # Nothing skipped means we really did see everything.
        enumeration = (
            Enumeration.COMPLETE if skipped == 0 else Enumeration.PARTIAL
        )
        return ChangeBatch(
            observations=observations,
            deletions=[],
            cursor={
                COLLECTION_ETAGS: etags,
                "walked": len(walked),
                "skipped": skipped,
            },
            enumeration=enumeration,
            # Only meaningful for PARTIAL, and only the collections whose
            # contents we actually listed.
            scopes=walked if enumeration is Enumeration.PARTIAL else [],
        )

    def get_object(self, object_id: str) -> SourceObservation | None:
        entries = self._propfind(object_id, depth="0")
        for entry in entries:
            return SourceObservation(
                path=entry["path"],
                name=posixpath.basename(entry["path"].rstrip("/")),
                source_object_id=entry["fileid"],
                is_dir=entry["is_dir"],
                size=entry["size"],
                mime_type=entry["mime_type"],
                modified_at=entry["modified_at"],
                etag=entry["etag"],
            )
        return None

    def get_content(self, object_id: str) -> bytes:
        response = self._client.get(self._url(object_id))
        if response.status_code >= 400:
            raise WebDavError(f"GET {object_id!r} returned {response.status_code}")
        return response.content

    def get_metadata(self, object_id: str) -> dict[str, Any]:
        entries = self._propfind(object_id, depth="0")
        return entries[0] if entries else {}

    def get_permissions(self, object_id: str) -> dict[str, Any] | None:
        """Not an ACL.

        `oc:permissions` describes what the authenticated account may do, not
        who else can see the file, so the connector declares
        `permissions=False` and returns the raw string for the record only.
        """
        meta = self.get_metadata(object_id)
        perms = meta.get("permissions")
        return {"caller_rights": perms} if perms else None

    def resolve_path(self, object_id: str) -> str | None:
        obs = self.get_object(object_id)
        return obs.path if obs else None

    def close(self) -> None:
        closer = getattr(self._client, "close", None)
        if callable(closer):
            closer()
