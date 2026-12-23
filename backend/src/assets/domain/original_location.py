"""The Original location: where a copied asset's bytes came from, kept as a record only.

A connector that copies a file out of another system (a cloud bucket or container, a
file-sharing service) into Media Lake's storage reports where the file lives there
(``PUT /assets/{id}/source-facts``, ``location``). The Assets service keeps that as one
location row on the asset's source component, beside the copy Media Lake reads:

* ``origin`` is ``external`` (:data:`ORIGIN_EXTERNAL`): not deliverable, never read for
  bytes. The other two values, ``managed`` and ``connector``, choose a delivery plane;
* ``root_id`` is the reporting connector's source root, ``source:{connectorId}``
  (``domain.storage_roots``), whose locator names the provider, bucket and account;
* ``uri`` is built from that locator (:func:`original_uri`);
* ``storage_status`` is ``available`` or ``deleted``.

No location pointer (``LOCPTR``) is ever written for it, so a by-location lookup can
never resolve it, and it is stored outside the ``REP#`` sort-key range every byte reader
uses (``infra.keys.sk_external_location``). Only the asset read and the source-facts
service ask for it (``AssetRepository.list_locations(include_external=True)``).

Pure: no I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any
from urllib.parse import quote

from domain.purposes import SOURCE_ORIGINAL
from domain.roles import location_id_for
from domain.storage_roots import Locator, StorageRoot

#: The ``origin`` of an Original location.
ORIGIN_EXTERNAL = "external"

STATE_AVAILABLE = "available"
STATE_DELETED = "deleted"
STATES = (STATE_AVAILABLE, STATE_DELETED)

#: A source system's object name or path, as the source keeps it: 1 to 1,024 bytes.
MAX_KEY_BYTES = 1024

#: How an Original's ``uri`` is built from its source root, per provider. These are the
#: documented address forms of each source system (``openwiki/domains/assets/data-model.md``,
#: "Original location"); a provider not listed gets ``{provider}://{key}``.
_URI_FORMS: dict[str, str] = {
    "gcs": "gs://{bucket}/{key}",
    "azure-blob": "https://{account}.blob.core.windows.net/{bucket}/{key}",
}


def is_external(location: Mapping[str, Any] | None) -> bool:
    """Whether a location row (or response) is an Original: a record, never bytes."""
    return bool(location) and location.get("origin") == ORIGIN_EXTERNAL


def without_external(locations: Iterable[dict]) -> list[dict]:
    """``locations`` less every Original."""
    return [loc for loc in locations if not is_external(loc)]


def _percent_encode_path(key: str) -> str:
    """``key`` as a URL path: each ``/``-separated segment percent-encoded as UTF-8.

    Only the unreserved characters (letters, digits, ``-._~``) stay as they are, so a
    space, ``#``, ``?``, ``%`` and any non-ASCII character are encoded and the address
    reads back as the same name. The ``/`` between segments is kept.
    """
    return "/".join(quote(segment, safe="") for segment in key.split("/"))


#: Providers whose address is a URL: the key is encoded as a path. A provider not listed
#: keeps the key as the source names it (Google's ``gs://`` form takes the raw name).
_KEY_ENCODERS: dict[str, Callable[[str], str]] = {
    "azure-blob": _percent_encode_path,
}


def original_uri(locator: Locator, key: str) -> str:
    """The Original's address in its source system."""
    form = _URI_FORMS.get(locator.provider)
    if form is None:
        return f"{locator.provider}://{key}"
    encode = _KEY_ENCODERS.get(locator.provider)
    shown = encode(key) if encode is not None else key
    return form.format(bucket=locator.bucket, account=locator.account_id, key=shown)


def original_location_id(component_id: str, root_id: str) -> str:
    """One Original per component and source root: a moved key updates the same row."""
    return location_id_for(component_id, ORIGIN_EXTERNAL, root_id)


def key_is_valid(key: str) -> bool:
    return isinstance(key, str) and 1 <= len(key.encode("utf-8")) <= MAX_KEY_BYTES


def source_component(
    locations: Iterable[Mapping[str, Any]],
    representations: Iterable[Mapping[str, Any]],
    *,
    connector_id: str,
) -> tuple[str, str] | None:
    """``(representation_id, component_id)`` the Original belongs on, or ``None``.

    The component of the asset's ``source/original`` representation that holds the copy:
    the one with a current (not superseded) location in ``connector_id``'s own root when
    there is one, else the first such component in id order. ``locations`` must not hold
    Originals.
    """
    source_reps = {
        str(rep.get("representation_id"))
        for rep in representations
        if SOURCE_ORIGINAL in (rep.get("purposes") or [])
    }
    candidates = sorted(
        (
            loc.get("root_id") != connector_id,
            str(loc.get("representation_id")),
            str(loc.get("component_id")),
        )
        for loc in locations
        if not is_external(loc)
        and loc.get("representation_id") in source_reps
        and loc.get("component_id")
        and loc.get("storage_status") != "superseded"
    )
    if not candidates:
        return None
    _, rep_id, comp_id = candidates[0]
    return rep_id, comp_id


def merged_location(stored: Mapping[str, Any] | None, reported: Mapping[str, Any]) -> dict:
    """The facts' ``location`` after a report: ``{key, version_id?, state}``.

    A report without ``version_id`` keeps the stored one while the key is the same.
    """
    merged: dict[str, Any] = {"key": reported["key"], "state": reported["state"]}
    if reported.get("version_id"):
        merged["version_id"] = reported["version_id"]
    elif stored and stored.get("key") == reported["key"] and stored.get("version_id"):
        merged["version_id"] = stored["version_id"]
    return merged


def original_row(
    root: StorageRoot,
    *,
    representation_id: str,
    component_id: str,
    location: Mapping[str, Any],
    removed_at_source: bool,
    now_iso: str,
) -> dict:
    """The Original's location row (keys are added by the repository).

    ``location`` is the facts' ``location``. The state is ``deleted`` when the source
    removed the file (``removed_at_source``) or the report says so.
    """
    key = str(location["key"])
    deleted = removed_at_source or location.get("state") == STATE_DELETED
    return {
        "location_id": original_location_id(component_id, root.root_id),
        "representation_id": representation_id,
        "component_id": component_id,
        "root_id": root.root_id,
        "provider": root.locator.provider,
        "key": key,
        "uri": original_uri(root.locator, key),
        "object_version_id": location.get("version_id") or None,
        "origin": ORIGIN_EXTERNAL,
        "storage_status": STATE_DELETED if deleted else STATE_AVAILABLE,
        "updated_at": now_iso,
    }
