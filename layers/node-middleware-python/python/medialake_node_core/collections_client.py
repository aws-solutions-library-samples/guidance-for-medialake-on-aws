"""Collections from a node: one client, one error mapping, one reader of item references.

The nodes in the ``collections`` category (``get-collection``, ``list-collections``,
``create-collection``, ``update-collection``, ``delete-collection``,
``list-collection-items``, ``add-collection-items``, ``update-collection-item`` and
``remove-collection-items``) all call the Collections API. This module is the one place
that knows its wire, so nine handlers do not each build a URL, unwrap the envelope and
map a status their own way.

What a node may reach is decided by the custom authorizer and the Collections service,
never here. The node signs as its pipeline's own role and names its run; the authorizer
then decides the call as the person who started the run, as the pipeline's run-as user or
team, or as the pipeline itself (collections shared with everyone). The service answers 404
for a collection that actor cannot read and 403 for one it can read but not change.

Usage::

    from medialake_node_core.collections_client import CollectionsClient, to_ref

    client = CollectionsClient(ctx.http)
    page = client.list_items(collection_id, limit=200)
    outcome = client.add_items(collection_id, [to_ref(row) for row in rows])
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlparse

from medialake_node_core.errors import (
    NodeContractError,
    NodePermanentError,
    NodeTransientError,
    raise_for_status,
)
from medialake_node_core.refs import RefError, parse_ref, ref_key
from medialake_node_core.service_urls import ServicePaths, get_base_url

__all__ = [
    "MAX_BULK_ITEMS",
    "MAX_PAGE_SIZE",
    "CollectionsClient",
    "Page",
    "chunks",
    "collections_endpoint",
    "merge_metadata",
    "ref_key_of",
    "resolve_collection_id",
    "resolve_items",
    "to_ref",
    "walk",
]

#: The most entries the Collections API takes in one add or remove call.
MAX_BULK_ITEMS = 250

#: The largest page ``GET /collections/{id}/items`` returns.
MAX_PAGE_SIZE = 200

#: The largest page ``GET /collections`` returns.
MAX_LIST_PAGE_SIZE = 100

#: The API Gateway stage the Collections API is deployed under.
_STAGE = "/v1"

#: How often an update is retried when another writer changed the collection between
#: this node's read of its version and its write.
_VERSION_RETRIES = 3

_SERVICE = "Collections Service"

#: The ``kind`` of a platform reference. A row whose ``kind`` is anything else (a lane
#: row's own ``kind``) is read by its fields, not passed through as a reference.
_REF_KINDS = ("asset", "asset_segment", "entity")

#: Keys that say a row's start and end in SECONDS, in the order they are tried. Lane rows
#: (``scene_records``, shots, transcript sentences) use the first pair.
_SECONDS_KEYS = (
    ("start_time", "end_time"),
    ("startTime", "endTime"),
    ("start", "end"),
    ("startSeconds", "endSeconds"),
)


def collections_endpoint(sub_path: str = "") -> str:
    """The absolute ``/v1/collections`` URL, with ``sub_path`` appended.

    The deploy worker injects ``PLATFORM_API_BASE_URL`` with the ``/v1`` stage already on
    it, while the legacy variables may be a bare origin. The stage is appended only when
    the base does not already end with it: without it API Gateway answers a bare 403
    before the authorizer runs, and with it twice it answers 404.

    Raises:
        RuntimeError: no base URL is configured.
    """
    base = get_base_url()
    if urlparse(base).path.rstrip("/") != _STAGE:
        base = f"{base}{_STAGE}"
    url = f"{base}{ServicePaths.COLLECTIONS}"
    if sub_path:
        url = f"{url}/{sub_path.lstrip('/')}"
    return url


def walk(data: Any, path: str | None) -> Any:
    """Dot-path walk into ``data``; ``None`` when any step is missing."""
    if not path:
        return None
    node = data
    for part in str(path).split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def chunks(values: Sequence[Any], size: int = MAX_BULK_ITEMS) -> Iterator[Sequence[Any]]:
    """``values`` in runs of at most ``size``."""
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _seconds_range(row: dict[str, Any]) -> tuple[float, float] | None:
    for start_key, end_key in _SECONDS_KEYS:
        start, end = row.get(start_key), row.get(end_key)
        if isinstance(start, bool) or isinstance(end, bool):
            continue
        if isinstance(start, (int, float)) and isinstance(end, (int, float)):
            return float(start), float(end)
    return None


def _time_range_extent(start: float, end: float) -> dict[str, Any]:
    """A ``time_range`` extent from seconds, held as whole milliseconds.

    Integers at rate 1000 keep the reference key exact: a float duration would be read
    as whatever decimal it happens to print as.
    """
    start_ms = round(start * 1000)
    duration_ms = round(end * 1000) - start_ms
    if start_ms < 0 or duration_ms <= 0:
        raise NodeContractError(
            f"A segment needs 0 <= start < end in seconds, got start={start} end={end}"
        )
    return {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": start_ms, "rate": 1000},
            "duration": {"value": duration_ms, "rate": 1000},
        },
    }


def to_ref(value: Any, *, default_asset_id: str | None = None) -> dict[str, Any]:
    """The platform reference ``value`` stands for, in its wire form.

    Reads what upstream nodes actually emit, so a pipeline does not need a reshaping
    step between them and a collection:

    * a string: that asset;
    * a reference (``{"kind": ...}``): itself;
    * a collection item (``{"ref": {...}}``, what ``list-collection-items`` emits): its
      reference;
    * ``{"entityId"}`` / ``{"entity_id"}``: that entity;
    * ``{"assetId"}`` / ``{"asset_id"}``, with an ``extent`` or a start and end in
      seconds (``start_time``/``end_time``, ``startTime``/``endTime``, ``start``/``end``):
      that part of the asset; without either, the whole asset.

    A row with a time range and no asset id is a part of ``default_asset_id`` (a lane
    row of the run's subject asset).

    Raises:
        NodeContractError: the value names nothing, or its reference is not valid.
    """
    if isinstance(value, str):
        if not value.strip():
            raise NodeContractError("An item is an empty string, which names no asset")
        candidate: dict[str, Any] = {"kind": "asset", "assetId": value.strip()}
    elif not isinstance(value, dict):
        raise NodeContractError(
            f"An item must be an asset id or an object, got {type(value).__name__}"
        )
    elif isinstance(value.get("ref"), dict):
        candidate = value["ref"]
    elif value.get("kind") in _REF_KINDS:
        candidate = value
    else:
        entity_id = value.get("entityId") or value.get("entity_id")
        asset_id = value.get("assetId") or value.get("asset_id") or default_asset_id
        seconds = _seconds_range(value)
        if entity_id and not (value.get("assetId") or value.get("asset_id")):
            candidate = {"kind": "entity", "entityId": str(entity_id)}
        elif not asset_id:
            raise NodeContractError(
                "An item names no asset or entity: give assetId, entityId, a ref, or an "
                f"asset id string. Keys present: {sorted(value)[:12]}"
            )
        elif isinstance(value.get("extent"), dict):
            candidate = {
                "kind": "asset_segment",
                "assetId": str(asset_id),
                "extent": value["extent"],
            }
        elif seconds is not None:
            candidate = {
                "kind": "asset_segment",
                "assetId": str(asset_id),
                "extent": _time_range_extent(*seconds),
            }
        else:
            candidate = {"kind": "asset", "assetId": str(asset_id)}
    try:
        parse_ref(candidate)
    except RefError as exc:
        raise NodeContractError(f"An item is not a valid reference: {exc}") from exc
    return candidate


def ref_key_of(value: Any, *, default_asset_id: str | None = None) -> str:
    """The reference key of ``value``: the key itself, an item's ``refKey``, or the key
    of whatever :func:`to_ref` reads it as."""
    if isinstance(value, str) and value.partition("#")[0] in ("ASSET", "ASEG", "ENTITY"):
        return value
    if isinstance(value, dict):
        key = value.get("refKey") or value.get("ref_key")
        if isinstance(key, str) and key:
            return key
    return ref_key(parse_ref(to_ref(value, default_asset_id=default_asset_id)))


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def resolve_collection_id(config: dict[str, Any], data: Any) -> str:
    """The collection a node acts on: its ``collectionId`` parameter, else ``collection_id``
    from the upstream output (what the other collection nodes emit at the top level).

    Raises:
        NodeContractError: neither names a collection.
    """
    found = _text(config.get("collectionId"))
    if not found and isinstance(data, dict):
        found = _text(data.get("collection_id")) or _text(data.get("collectionId"))
    if not found:
        raise NodeContractError(
            "No collection: set 'collectionId', or wire an upstream node whose output "
            "carries collection_id."
        )
    return found


def resolve_items(config: dict[str, Any], data: Any, *, key: str = "items") -> list[Any]:
    """The raw entries a node was asked to act on.

    The ``items`` parameter wins (a JSON list, or one entry); when it is empty the list at
    ``itemsSourcePath`` in the upstream output is read. An empty result is an error rather
    than a quiet no-op: a path that resolves to nothing is nearly always a wiring mistake,
    and a step reporting success over it hides the mistake.

    Raises:
        NodeContractError: no entries, or a value that is not a list.
    """
    raw = config.get(key)
    source = f"'{key}'"
    if raw in (None, "", [], {}):
        path = _text(config.get(f"{key}SourcePath"))
        raw = walk(data, path) if path else None
        source = f"'{key}SourcePath' ({path})" if path else f"'{key}' or '{key}SourcePath'"
    if raw in (None, "", [], {}):
        raise NodeContractError(f"No items: {source} resolved to nothing.")
    if isinstance(raw, (str, dict)):
        raw = [raw]
    if not isinstance(raw, list):
        raise NodeContractError(f"Items must be a list, got {type(raw).__name__} from {source}.")
    return raw


def merge_metadata(
    current: dict[str, Any] | None,
    values: dict[str, Any] | None,
    *,
    mode: str = "merge",
    remove_keys: Iterable[str] = (),
) -> dict[str, Any]:
    """The metadata a collection should have after an update.

    The Collections API replaces ``metadata`` whole, so the three things a pipeline
    wants (set some fields, replace everything, delete some fields) are computed here
    from the collection's current metadata.

    Args:
        current: The collection's metadata now.
        values: The fields to write.
        mode: ``merge`` keeps the fields ``values`` does not name; ``replace`` drops them.
        remove_keys: Top-level fields to delete, applied last.
    """
    if mode not in ("merge", "replace"):
        raise NodeContractError(f"metadataMode must be merge or replace, not {mode!r}")
    result = dict(current or {}) if mode == "merge" else {}
    result.update(values or {})
    for key in remove_keys:
        result.pop(str(key), None)
    return result


@dataclass(frozen=True)
class Page:
    """One page of a listing and the cursor of the next (``None`` at the end)."""

    items: list[dict[str, Any]] = field(default_factory=list)
    next_cursor: str | None = None


def _json(response: Any) -> dict[str, Any]:
    try:
        payload = response.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _data(payload: dict[str, Any]) -> Any:
    return payload.get("data") if "data" in payload else payload


def _error(payload: dict[str, Any]) -> tuple[str, str]:
    error = payload.get("error")
    if not isinstance(error, dict):
        return "", ""
    return str(error.get("code") or ""), str(error.get("message") or "")


class CollectionsClient:
    """The Collections API as a node calls it.

    Args:
        http: The middleware HTTP client (``ctx.http``), which signs the call as the
            pipeline's service identity and sets the tenant header.
        endpoint: Override :func:`collections_endpoint` (tests).
    """

    def __init__(self, http: Any, *, endpoint: str | None = None) -> None:
        self._http = http
        self._endpoint = (endpoint or collections_endpoint()).rstrip("/")

    # -- transport ---------------------------------------------------------------------

    def _url(self, *parts: str) -> str:
        return "/".join([self._endpoint, *(quote(str(p), safe="") for p in parts)])

    def _answer(self, response: Any, action: str, *, conflict_ok: bool = False) -> Any:
        """The ``data`` of a success, or the contract error the status calls for.

        - 404: :class:`NodePermanentError`. The service answers 404 both for a collection
          that does not exist and for one this pipeline cannot read, so a caller never
          learns which; a retry changes neither.
        - 409: ``None`` when ``conflict_ok`` (the caller re-reads and tries again),
          otherwise :class:`NodeTransientError`.
        - anything else: the contract class for the status (``raise_for_status``).
        """
        status = int(getattr(response, "status_code", 0) or 0)
        if 200 <= status < 300:
            return _data(_json(response))
        code, message = _error(_json(response))
        detail = f" ({code}: {message})" if code or message else ""
        if status == 404:
            raise NodePermanentError(
                f"{_SERVICE} answered 404 {action}{detail}: it does not exist, or this "
                "pipeline has no access to it"
            )
        if status == 409:
            if conflict_ok:
                return None
            raise NodeTransientError(f"{_SERVICE} answered 409 {action}{detail}")
        raise_for_status(response, service=_SERVICE, action=action)
        raise NodeContractError(f"{_SERVICE} answered HTTP {status} {action}")

    @staticmethod
    def _page(data: Any) -> Page:
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise NodeContractError(f"{_SERVICE} answered a listing with no items list")
        pagination = data.get("pagination") or {}
        cursor = pagination.get("nextCursor") if isinstance(pagination, dict) else None
        return Page(items=data["items"], next_cursor=cursor or None)

    # -- collections -------------------------------------------------------------------

    def get(self, collection_id: str) -> dict[str, Any]:
        """One collection: name, description, type, owner, metadata, counts, version."""
        response = self._http.get(self._url(collection_id))
        return self._answer(response, f"reading collection {collection_id}")

    def list(
        self,
        *,
        parent_id: str | None = None,
        root_only: bool = False,
        owner_id: str | None = None,
        type_id: str | None = None,
        search: str | None = None,
        sort: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Page:
        """One page of the collections this pipeline can read."""
        params: dict[str, Any] = {"limit": max(1, min(int(limit), MAX_LIST_PAGE_SIZE))}
        for name, value in (
            ("parentId", parent_id),
            ("ownerId", owner_id),
            ("typeId", type_id),
            ("search", search),
            ("sort", sort),
            ("cursor", cursor),
        ):
            if value:
                params[name] = value
        if root_only:
            params["rootOnly"] = "true"
        response = self._http.get(self._endpoint, params=params)
        return self._page(self._answer(response, "listing collections"))

    def create(
        self,
        *,
        name: str,
        description: str = "",
        parent_id: str | None = None,
        type_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        owner: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Create a collection. Empty values are left out so the API's defaults apply."""
        body: dict[str, Any] = {"name": name}
        if description:
            body["description"] = description
        if parent_id:
            body["parentId"] = parent_id
        if type_id:
            body["typeId"] = type_id
        if metadata:
            body["metadata"] = metadata
        if owner:
            body["owner"] = owner
        response = self._http.post(self._endpoint, json=body)
        return self._answer(response, f"creating collection {name!r}")

    def update(
        self,
        collection_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        metadata: dict[str, Any] | None = None,
        metadata_mode: str = "merge",
        remove_metadata_keys: Iterable[str] = (),
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        """Change a collection's name, description or metadata.

        The API writes only at the version the caller read. With ``expected_version``
        the write is made once at that version; without it the collection is read, the
        change applied to what was read, and a write that loses the race is read again
        and retried, so two steps updating one collection do not undo each other.

        Raises:
            NodeTransientError: the collection kept changing, or ``expected_version``
                is no longer its version.
        """
        removals = [str(k) for k in remove_metadata_keys]
        touches_metadata = metadata is not None or bool(removals)
        attempts = 1 if expected_version is not None else _VERSION_RETRIES
        for _ in range(attempts):
            current = self.get(collection_id)
            body: dict[str, Any] = {
                "expectedVersion": expected_version or int(current.get("version") or 0)
            }
            if name is not None:
                body["name"] = name
            if description is not None:
                body["description"] = description
            if touches_metadata:
                body["metadata"] = merge_metadata(
                    current.get("metadata") if isinstance(current.get("metadata"), dict) else {},
                    metadata,
                    mode=metadata_mode,
                    remove_keys=removals,
                )
            response = self._http.patch(self._url(collection_id), json=body)
            answer = self._answer(
                response, f"updating collection {collection_id}", conflict_ok=True
            )
            if answer is not None:
                return answer
        raise NodeTransientError(
            f"Collection {collection_id} changed while it was being updated "
            f"({attempts} attempt(s)); the update was not written"
        )

    def delete(self, collection_id: str) -> dict[str, Any]:
        """Soft-delete a collection. It can be recovered until its retention runs out."""
        response = self._http.delete(self._url(collection_id))
        return self._answer(response, f"deleting collection {collection_id}")

    # -- items -------------------------------------------------------------------------

    def list_items(
        self,
        collection_id: str,
        *,
        limit: int = MAX_PAGE_SIZE,
        cursor: str | None = None,
        excluded: bool = False,
    ) -> Page:
        """One page of a collection's items, in the collection's own order."""
        params: dict[str, Any] = {"limit": max(1, min(int(limit), MAX_PAGE_SIZE))}
        if cursor:
            params["cursor"] = cursor
        parts = [collection_id, "items"] + (["excluded"] if excluded else [])
        response = self._http.get(self._url(*parts), params=params)
        return self._page(self._answer(response, f"listing items of collection {collection_id}"))

    def all_items(
        self, collection_id: str, *, max_items: int, excluded: bool = False
    ) -> tuple[list[dict[str, Any]], bool]:
        """Items in order, up to ``max_items``; the flag says more were left unread."""
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        while len(items) < max_items:
            page = self.list_items(
                collection_id,
                limit=min(MAX_PAGE_SIZE, max_items - len(items)),
                cursor=cursor,
                excluded=excluded,
            )
            items.extend(page.items)
            cursor = page.next_cursor
            if not cursor or not page.items:
                return items, False
        return items, bool(cursor)

    def _bulk(self, collection_id: str, verb: str, key: str, values: Sequence[Any]) -> dict:
        """Run a bulk call in runs of 250 and fold the answers into one."""
        results: list[Any] = []
        changed: list[Any] = []
        summary = {"added": 0, "removed": 0, "skipped": 0, "failed": 0}
        path = [collection_id, "items"] + (["remove"] if verb == "remove" else [])
        for run in chunks(values):
            response = self._http.post(self._url(*path), json={key: list(run)})
            data = self._answer(response, f"{verb} items of collection {collection_id}")
            if not isinstance(data, dict):
                raise NodeContractError(f"{_SERVICE} answered an item write with no result")
            results.extend(data.get("results") or [])
            changed.extend(data.get("items") or [])
            for name in summary:
                summary[name] += int((data.get("summary") or {}).get(name) or 0)
        return {"results": results, "items": changed, "summary": summary}

    def add_items(self, collection_id: str, refs: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """Add references by hand. Each is ``added``, ``skipped`` (already there) or
        ``failed`` on its own."""
        return self._bulk(collection_id, "add", "items", refs)

    def remove_items(self, collection_id: str, ref_keys: Sequence[str]) -> dict[str, Any]:
        """Remove items by reference key. An item a rule feeds becomes excluded."""
        return self._bulk(collection_id, "remove", "refKeys", ref_keys)

    def move_item(
        self,
        collection_id: str,
        item_ref_key: str,
        *,
        after: str | None = None,
        before: str | None = None,
    ) -> dict[str, Any]:
        """Put an item after one neighbour, before another, or between the two."""
        body = {k: v for k, v in (("after", after), ("before", before)) if v}
        response = self._http.patch(self._url(collection_id, "items", item_ref_key), json=body)
        return self._answer(response, f"moving an item of collection {collection_id}")

    def replace_item_range(
        self, collection_id: str, item_ref_key: str, ref: dict[str, Any]
    ) -> dict[str, Any]:
        """Give a segment item a new range; it keeps its place in the order."""
        response = self._http.patch(
            self._url(collection_id, "items", item_ref_key), json={"ref": ref}
        )
        return self._answer(response, f"changing an item of collection {collection_id}")
