"""Representation versions: identity, order and label kept apart.

A representation version is identified by an opaque ``version_id`` (a ULID), assigned
when the version arrives and never reused. Where it sits among the others is its
``order_key``: when its bytes appeared in storage (the object's modified time, then the
S3 sequencer for the same key), or the registration time when storage says nothing. Its
``label`` (``v1``, ``v2``, …) is the position by ``order_key``, for people only, and
shifts when an older version arrives late.

Every version, the current one included, is one row ``{rep}#{order_key}#{id}`` on the
asset's ``REPHIST`` partition (out of the ``REP#`` range an asset read walks);
META mirrors the current version and names it in ``current_version_id``. A version's
content (its components and the locations that held them) is written once; what is
known about it (``restorable``, a hash computed later, ``removed_at``) is updated.

Derived representations keep one slot per source version: the render made from
that version, replaced by a later render for the same version, dropped with it.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_lambda_powertools import Logger

from shared_utilities.time_utils import utc_iso
from shared_utilities.ulid import new_ulid

logger = Logger(child=True)

_STRIPPED = ("PK", "SK", "GSI1PK", "GSI1SK", "entity_type")
_UNSET = object()
#: Fields of a version row that never belong on the live META.
_ROW_ONLY = frozenset(
    {
        "version_id",
        "order_key",
        "components",
        "component_locations",
        "restorable",
        "imported",
        "removed_at",
        "restored_from",
        "created_by_run_id",
        "object_modified_at",
        "sequencer",
        "late",
    }
)
#: Fields of the live META that never belong on a version row: the version-set revision
#: and the summary computed at it (see :func:`version_summary`).
_META_ONLY = frozenset({"versions_rev", "version_summary"})
#: S3 sequencers are hex tokens comparable only for one key, and "a longer value is
#: not necessarily larger", so the order key left-pads them.
_SEQUENCER_WIDTH = 24


def _base(rep: dict) -> dict:
    return {k: v for k, v in rep.items() if k not in _STRIPPED}


def _meta_of(row: dict) -> dict:
    """The live META fields for a version row that is becoming current."""
    return {
        k: v
        for k, v in row.items()
        if k not in _ROW_ONLY and k not in _STRIPPED and k not in _META_ONLY
    }


def order_key(
    *, object_modified_at: str | None, sequencer: str | None, fallback: str | None = None
) -> str:
    """Where a version sorts: storage time, then the S3 sequencer, else registration time."""
    stamp = object_modified_at or fallback or utc_iso()
    seq = (sequencer or "").upper().rjust(_SEQUENCER_WIDTH, "0") if sequencer else ""
    return f"{stamp}#{seq}"


def classification_of(rep: dict) -> dict:
    """Purposes, structure and size, carried on version events so a consumer can label
    "run -> Viewing Proxy v4" without re-reading the asset tree."""
    return {
        "purposes": list(rep.get("purposes") or []),
        "structure": rep.get("structure") or "",
        "size_bytes": rep.get("size_bytes"),
    }


def _stamp_run_attribution(row: dict, produced_by: dict | None) -> None:
    """``created_by_run_id`` names the pipeline execution that produced THIS version's
    bytes; a version not produced by a run clears it rather than inherit the prior's."""
    run_id = (produced_by or {}).get("pipeline_run_id")
    if run_id:
        row["created_by_run_id"] = run_id
    else:
        row.pop("created_by_run_id", None)


def _content_of(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Components and the locations that hold their bytes, projected for a version row.

    Captured because component and location rows are shared across versions: without
    this the prior version's object survives in storage with nothing in the catalog
    able to name it. A location names its root, key and object version, so a
    version resolves through the root like a live location.
    """
    components = [
        {
            "component_id": row.get("component_id"),
            "role": row.get("role"),
            "kind": row.get("kind"),
            "format": row.get("format"),
            "content_hash": row.get("content_hash"),
            "checksum_algorithm": row.get("checksum_algorithm"),
            "size_bytes": row.get("size_bytes"),
            "sequence": row.get("sequence"),
        }
        for row in rows
        if row.get("entity_type") == "component" and row.get("component_id")
    ]
    locations = []
    for row in rows:
        if row.get("entity_type") != "location" or not row.get("uri"):
            continue
        # A location a later version retired belongs to that version's history.
        if row.get("storage_status") == "superseded":
            continue
        loc = {
            "component_id": row.get("component_id"),
            "location_id": row.get("location_id"),
            "root_id": row.get("root_id"),
            "key": row.get("key"),
            "provider": row.get("provider"),
            "uri": row.get("uri"),
            "content_hash": row.get("content_hash"),
            "object_version_id": row.get("object_version_id"),
            "storage_class": row.get("storage_class", "STANDARD"),
            "storage_status": row.get("storage_status", "available"),
            "origin": row.get("origin", "connector"),
        }
        locations.append({k: v for k, v in loc.items() if v is not None})
    return components, locations


def version_row(
    meta: dict,
    *,
    version_id: str,
    order_key: str,
    components: list[dict],
    locations: list[dict],
    restorable: bool = True,
    **extra,
) -> dict:
    row = {
        **_meta_of(_base(meta)),
        "version_id": version_id,
        "order_key": order_key,
        "restorable": restorable,
        **extra,
    }
    if components:
        row["components"] = components
    if locations:
        row["component_locations"] = locations
    return row


def first_version(
    *,
    tenant_id: str,
    asset_id: str,
    representation: dict,
    components: list[dict],
    locations: list[dict],
    object_modified_at: str | None,
    sequencer: str | None,
    produced_by: dict | None = None,
) -> dict:
    """The row of a newly registered representation's one version.

    Returns the row; the caller writes it with the mint transaction and puts
    ``current_version_id`` on META.
    """
    now = utc_iso()
    row = version_row(
        representation,
        version_id=new_ulid(),
        order_key=order_key(
            object_modified_at=object_modified_at, sequencer=sequencer, fallback=now
        ),
        components=components,
        locations=locations,
        object_modified_at=object_modified_at,
        sequencer=sequencer,
        created_at=now,
        tenant_id=tenant_id,
        asset_id=asset_id,
    )
    # The row's own hash: a single component's hash is the version's (what
    # ``version_matching_hash`` compares a restore's copy or a late event against).
    if not row.get("content_hash"):
        hashes = {c.get("content_hash") for c in components if c.get("content_hash")}
        if len(hashes) == 1:
            row["content_hash"] = hashes.pop()
    _stamp_run_attribution(row, produced_by)
    return row


#: Fields of a META written before version ids that the version model no longer has: the
#: integer ``version`` (replaced by the opaque ``version_id``).
_PRE_VERSION_ID_FIELDS = ("version",)


def adopt_unversioned_representation(
    repo, *, tenant_id: str, asset_id: str, rep_id: str
) -> str | None:
    """Give a representation registered before version ids its first version.

    Such a representation has a META with no ``current_version_id`` and no version
    rows, so a trigger observes it with an empty version id, a consumer cannot pin it
    and a supersede has no prior row to finalise. The adopted version captures the
    live components and locations, exactly as a first registration's would, and
    sorts by the registration time recorded on META (now, when META has none).

    Returns the new version id, or ``None`` when the representation is missing, is a
    source rendition (its rows are owned by the connector's snapshot writes, which keep
    no version history) or already names a current version (a registration or another
    backfill got there first).
    """
    from domain.source_renditions import is_rendition_representation  # noqa: PLC0415

    meta = repo.get_representation(tenant_id, asset_id, rep_id)
    if not meta or meta.get("current_version_id"):
        return None
    if is_rendition_representation(rep_id, meta):
        return None
    components, locations = _content_of(
        repo.get_representation_subtree(tenant_id, asset_id, rep_id)
    )
    base = {k: v for k, v in meta.items() if k not in _PRE_VERSION_ID_FIELDS}
    registered_at = meta.get("created_at") or meta.get("updated_at")
    row = first_version(
        tenant_id=tenant_id,
        asset_id=asset_id,
        representation=base,
        components=components,
        locations=locations,
        object_modified_at=None,
        sequencer=None,
        produced_by=meta.get("produced_by"),
    )
    if registered_at:
        row["order_key"] = order_key(
            object_modified_at=None, sequencer=None, fallback=registered_at
        )
        row["created_at"] = registered_at
    if not repo.adopt_first_version(tenant_id, asset_id, rep_id, row):
        return None
    refresh_version_summary(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
    return row["version_id"]


def supersede_representation(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    new_content_hash: str | None,
    origin: str,
    user_id: str,
    changelog: str = "",
    new_size: int | None = None,
    produced_by: dict | None = None,
    new_technical: dict | object = _UNSET,
    new_derived_from: dict | None | object = _UNSET,
    prior_restorable: bool = True,
    object_modified_at: str | None = None,
    sequencer: str | None = None,
    restored_from: str | None = None,
) -> dict:
    """A new current version because the bytes changed.

    The prior version's row is finalised (``restorable`` false when its bytes are gone),
    the new version gets its own id and order key, and META mirrors it. The
    prior META is carried forward: ``new_size``, ``new_technical`` and
    ``new_derived_from`` describe the new bytes where the caller knows them.

    Returns ``{asset_id, representation_id, from_version_id, to_version_id,
    content_hash, origin, purposes, structure, size_bytes}``.

    The write is conditioned on the version-set revision read here as well as on the
    prior current version; when only the revision moved (a history row landed meanwhile)
    the supersede is rebuilt from a fresh read, up to three times.
    """
    from infra.repositories import VersionsRevMoved  # noqa: PLC0415

    for attempt in range(_SUPERSEDE_ATTEMPTS):
        try:
            res = _supersede_once(
                repo,
                tenant_id=tenant_id,
                asset_id=asset_id,
                rep_id=rep_id,
                new_content_hash=new_content_hash,
                origin=origin,
                user_id=user_id,
                changelog=changelog,
                new_size=new_size,
                produced_by=produced_by,
                new_technical=new_technical,
                new_derived_from=new_derived_from,
                prior_restorable=prior_restorable,
                object_modified_at=object_modified_at,
                sequencer=sequencer,
                restored_from=restored_from,
            )
        except VersionsRevMoved:
            if attempt == _SUPERSEDE_ATTEMPTS - 1:
                raise
            continue
        refresh_version_summary(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
        return res
    raise AssertionError("unreachable")  # pragma: no cover


_SUPERSEDE_ATTEMPTS = 3


def _supersede_once(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    new_content_hash: str | None,
    origin: str,
    user_id: str,
    changelog: str,
    new_size: int | None,
    produced_by: dict | None,
    new_technical: dict | object,
    new_derived_from: dict | None | object,
    prior_restorable: bool,
    object_modified_at: str | None,
    sequencer: str | None,
    restored_from: str | None,
) -> dict:
    current = repo.get_representation(tenant_id, asset_id, rep_id)
    if current is None:
        raise ValueError(f"representation {rep_id} not found for asset {asset_id}")
    prior_id = current.get("current_version_id")
    prior_row = repo.get_representation_version(tenant_id, asset_id, rep_id, prior_id)
    if prior_row is None:
        raise ValueError(f"representation {rep_id} has no current version row {prior_id}")
    now = utc_iso()
    base = _base(current)
    # The stored summary describes the version set before this supersede; the refresh
    # after it writes the new one.
    base.pop("version_summary", None)
    prior_final = {
        **_base(prior_row),
        # The prior version is finalised from the live rows it still describes.
        **dict(
            zip(
                ("components", "component_locations"),
                _content_of(repo.get_representation_subtree(tenant_id, asset_id, rep_id)),
                strict=True,
            )
        ),
        "restorable": prior_restorable and prior_row.get("restorable", True),
    }
    for k in ("components", "component_locations"):
        if not prior_final.get(k):
            prior_final.pop(k, None)

    new_meta = {
        **base,
        "content_hash": new_content_hash,
        "freshness": {"source_content_hash": new_content_hash, "generated_at": now},
        "changelog": changelog,
        "updated_at": now,
        "updated_by": user_id,
    }
    if new_size is not None:
        new_meta["size_bytes"] = new_size
    if new_technical is not _UNSET:
        new_meta["technical"] = {**(base.get("technical") or {}), **(new_technical or {})}
    if new_derived_from is not _UNSET:
        if new_derived_from is None:
            new_meta.pop("derived_from", None)
        else:
            new_meta["derived_from"] = new_derived_from
    new_row = version_row(
        new_meta,
        version_id=new_ulid(),
        order_key=order_key(
            object_modified_at=object_modified_at, sequencer=sequencer, fallback=now
        ),
        components=[],
        locations=[],
        object_modified_at=object_modified_at,
        sequencer=sequencer,
        created_at=now,
        tenant_id=tenant_id,
        asset_id=asset_id,
    )
    if restored_from:
        new_row["restored_from"] = restored_from
    _stamp_run_attribution(new_row, produced_by)
    new_meta["current_version_id"] = new_row["version_id"]
    repo.supersede_representation(
        tenant_id,
        asset_id,
        rep_id,
        prior_version_id=prior_id,
        prior_row=prior_final,
        new_row=new_row,
        new_meta=new_meta,
        expected_versions_rev=int(current.get("versions_rev") or 0),
    )
    return {
        "asset_id": asset_id,
        "representation_id": rep_id,
        "from_version_id": prior_id,
        "to_version_id": new_row["version_id"],
        "content_hash": new_content_hash,
        "origin": origin,
        **classification_of(new_meta),
    }


def refresh_current_version_content(repo, *, tenant_id: str, asset_id: str, rep_id: str) -> None:
    """Re-capture the current version row's components and locations from the live rows.

    Called after the live rows of the current version were written (a new version's
    component hash, its location's object version), so the row names its own bytes and
    a later supersede does not have to.
    """
    current = repo.get_representation(tenant_id, asset_id, rep_id)
    if not current or not current.get("current_version_id"):
        return
    components, locations = _content_of(
        repo.get_representation_subtree(tenant_id, asset_id, rep_id)
    )
    updates: dict = {"components": components or None, "component_locations": locations or None}
    hashes = {c.get("content_hash") for c in components if c.get("content_hash")}
    if current.get("content_hash"):
        updates["content_hash"] = current["content_hash"]
    elif len(hashes) == 1:
        updates["content_hash"] = hashes.pop()
    repo.update_representation_version(
        tenant_id, asset_id, rep_id, current["current_version_id"], updates
    )


def stamp_late_hash(
    repo, *, tenant_id: str, asset_id: str, rep_id: str, version_id: str | None = None
) -> str | None:
    """After a late hash attaches, record it on the version row and match a restore.

    A version registered without a CRC64NVME (S3's default upload checksum is CRC32)
    gets its hash later from the checksum worker. ``version_id`` names the row that hash
    belongs to; ``None`` means the current version, whose row is first re-captured from
    the live rows. When the row's bytes match a version stored before it, the row is
    stamped ``restored_from`` as a hashed registration would have been: a
    restore's copy is hashless at first too. Returns that version id, or ``None``.
    """
    if version_id is None:
        refresh_current_version_content(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
        version_id = (repo.get_representation(tenant_id, asset_id, rep_id) or {}).get(
            "current_version_id"
        )
    if not version_id:
        return None
    rows = repo.list_representation_versions(tenant_id, asset_id, rep_id)
    row = next((r for r in rows if r.get("version_id") == version_id), None)
    if row is None or row.get("restored_from") or not row.get("content_hash"):
        return None
    order = row.get("order_key") or ""
    earlier = [
        r for r in rows if r.get("version_id") != version_id and (r.get("order_key") or "") < order
    ]
    match = version_matching_hash(earlier, row["content_hash"])
    if match:
        repo.update_representation_version(
            tenant_id, asset_id, rep_id, version_id, {"restored_from": match}
        )
    return match


def record_history_version(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    representation: dict,
    component: dict,
    location: dict,
    object_version_id: str,
    object_modified_at: str | None,
    sequencer: str | None = None,
    size: int | None = None,
    content_hash: str | None = None,
    checksum_algorithm: str | None = None,
    imported: bool = False,
    late: bool = False,
    refresh: bool = True,
) -> dict | None:
    """A version that never becomes current: an imported older object version or
    an event that arrived after a newer version was applied.

    Inserted by its order key behind the versions newer than it. Returns the row, or
    ``None`` when this object version is already recorded on the representation.
    ``refresh=False`` leaves the version summary to a caller writing several rows.
    """
    for row in repo.list_representation_versions(tenant_id, asset_id, rep_id):
        for loc in row.get("component_locations") or []:
            if loc.get("object_version_id") == object_version_id and loc.get("uri") == location.get(
                "uri"
            ):
                return None
    now = utc_iso()
    row = version_row(
        {
            **representation,
            "size_bytes": size,
            "content_hash": content_hash,
            "updated_at": object_modified_at or now,
            "changelog": "Imported from the object's version history"
            if imported
            else "Recorded from a late storage event",
        },
        version_id=new_ulid(),
        order_key=order_key(
            object_modified_at=object_modified_at, sequencer=sequencer, fallback=now
        ),
        components=[
            {
                k: v
                for k, v in {
                    "component_id": component["component_id"],
                    "role": component.get("role"),
                    "kind": component.get("kind"),
                    "format": component.get("format"),
                    "size_bytes": size,
                    "content_hash": content_hash,
                    "checksum_algorithm": checksum_algorithm if content_hash else None,
                }.items()
                if v is not None
            }
        ],
        locations=[
            {
                k: v
                for k, v in {
                    "component_id": component["component_id"],
                    "location_id": location.get("location_id"),
                    "root_id": location.get("root_id"),
                    "key": location.get("key"),
                    "provider": location.get("provider"),
                    "uri": location.get("uri"),
                    "object_version_id": object_version_id,
                    "content_hash": content_hash,
                    "storage_class": location.get("storage_class", "STANDARD"),
                    "storage_status": "available",
                    "origin": location.get("origin", "connector"),
                }.items()
                if v is not None
            }
        ],
        imported=imported or None,
        late=late or None,
        object_modified_at=object_modified_at,
        sequencer=sequencer,
        created_at=now,
        tenant_id=tenant_id,
        asset_id=asset_id,
    )
    row = {k: v for k, v in row.items() if v is not None}
    if not repo.put_representation_version(tenant_id, asset_id, rep_id, row):
        return None
    if refresh:
        refresh_version_summary(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)
    return row


def attach_version_hash(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    object_version_id: str,
    content_hash: str,
    checksum_algorithm: str,
) -> str | None:
    """Give a non-current version row the hash of its bytes, once computed.

    Returns the version id, or ``None`` when no row holds that object version.
    """
    for row in repo.list_representation_versions(tenant_id, asset_id, rep_id):
        locs = row.get("component_locations") or []
        if not any(loc.get("object_version_id") == object_version_id for loc in locs):
            continue
        repo.update_representation_version(
            tenant_id,
            asset_id,
            rep_id,
            row["version_id"],
            {
                "content_hash": content_hash,
                "components": [
                    {**c, "content_hash": content_hash, "checksum_algorithm": checksum_algorithm}
                    for c in row.get("components") or []
                ],
                "component_locations": [{**loc, "content_hash": content_hash} for loc in locs],
            },
        )
        return row["version_id"]
    return None


class VersionNotRestorableError(ValueError):
    """The version exists, but its bytes no longer do."""


@dataclass(frozen=True)
class RestoreTarget:
    """What a restore has to copy back: the object version a catalog version names."""

    version_id: str
    root_id: str
    key: str
    object_version_id: str
    content_hash: str | None


def restore_target(
    repo, *, tenant_id: str, asset_id: str, rep_id: str, version_id: str
) -> RestoreTarget:
    """Resolve the object version behind catalog version ``version_id``.

    Restore copies the bytes back in storage through the connector Worker; this is the
    catalog side: which object version, and the hash the resulting registration should
    match to stamp ``restored_from``.

    Raises ``ValueError`` when the version is unknown, ``VersionNotRestorableError`` when
    its bytes are gone or it names no object version.
    """
    current = repo.get_representation(tenant_id, asset_id, rep_id)
    if current is None:
        raise ValueError(f"representation {rep_id} not found for asset {asset_id}")
    row = repo.get_representation_version(tenant_id, asset_id, rep_id, version_id)
    if row is None:
        raise ValueError(f"representation {rep_id} has no version {version_id}")
    if row.get("restorable") is False:
        raise VersionNotRestorableError(
            f"version {version_id} of {rep_id} cannot be restored: its bytes no longer exist"
        )
    loc = next(
        (
            loc
            for loc in row.get("component_locations") or []
            if loc.get("object_version_id") and loc.get("root_id") and loc.get("key")
        ),
        None,
    )
    if loc is None:
        raise VersionNotRestorableError(
            f"version {version_id} of {rep_id} names no object version to copy back"
        )
    return RestoreTarget(
        version_id=version_id,
        root_id=loc["root_id"],
        key=loc["key"],
        object_version_id=loc["object_version_id"],
        content_hash=loc.get("content_hash") or row.get("content_hash"),
    )


def version_matching_hash(versions: list[dict], content_hash: str | None) -> str | None:
    """The id of the most recent non-current version whose bytes have ``content_hash``.

    What a registration uses to stamp ``restored_from`` when a restore's copy arrives.
    """
    if not content_hash:
        return None
    for row in reversed(versions):
        if row.get("content_hash") == content_hash:
            return row["version_id"]
    return None


# ---------------------------------------------------------------------------
# Derivative slots
# ---------------------------------------------------------------------------


def current_slot(
    slots: list[dict], source_version_id: str | None, source_order: dict[str, str]
) -> dict | None:
    """The slot a derivative serves: its render for the current source version, else the
    newest earlier one (``stale: true``)."""
    if not slots:
        return None
    by_source = {s["source_version_id"]: s for s in slots}
    if source_version_id and source_version_id in by_source:
        return {**by_source[source_version_id], "stale": False}
    ordered = sorted(slots, key=lambda s: source_order.get(s["source_version_id"], ""))
    if source_version_id and source_version_id in source_order:
        earlier = [
            s
            for s in ordered
            if source_order[s["source_version_id"]] < source_order[source_version_id]
        ]
        if earlier:
            return {**earlier[-1], "stale": True}
    return {**ordered[-1], "stale": True}


def derivatives_by_source_version(
    source_rep_id: str, representations: list[dict], slots: dict[str, list[dict]]
) -> dict[str, list[dict]]:
    """What was produced from each version of ``source_rep_id``.

    ``slots`` maps a derived representation id to its slot rows. Returns
    ``{source_version_id: [{representation_id, purposes, rendered_at, run_id}]}``.
    """
    out: dict[str, list[dict]] = {}
    for rep in representations:
        rep_id = rep.get("representation_id")
        if not rep_id or rep_id == source_rep_id:
            continue
        if (rep.get("derived_from") or {}).get("representation_id") != source_rep_id:
            continue
        for slot in slots.get(rep_id) or []:
            out.setdefault(slot["source_version_id"], []).append(
                {
                    "representation_id": rep_id,
                    "purposes": list(rep.get("purposes") or []),
                    "rendered_at": slot.get("rendered_at"),
                    "run_id": slot.get("created_by_run_id"),
                }
            )
    for produced in out.values():
        produced.sort(key=lambda d: (d["purposes"][:1], d["rendered_at"] or ""))
    return out


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def labelled(versions: list[dict]) -> list[dict]:
    """Versions in storage order with their ``label`` (``v1``…) by position."""
    rows = sorted(versions, key=lambda r: (r.get("order_key") or "", r.get("version_id") or ""))
    return [{**row, "label": f"v{i}"} for i, row in enumerate(rows, start=1)]


def version_summary(versions: list[dict], current_id: str | None, rev: int) -> dict:
    """What a collapsed file card shows before its version list loads.

    A label is a position, so it is only true for the version set it was computed
    from: the summary records that set's revision (``rev``, META ``versions_rev``) and
    the current version, and :func:`summary_view` serves it only while both still hold.
    """
    rows = labelled(versions)
    return {
        "rev": int(rev),
        "current_version_id": current_id,
        "current_label": next(
            (r["label"] for r in rows if current_id and r.get("version_id") == current_id), None
        ),
        "version_count": len(rows),
    }


def summary_view(rep: dict) -> dict | None:
    """The stored summary as ``{current_label, version_count}``, or ``None`` when it is
    missing or was computed at another revision or current version."""
    stored = rep.get("version_summary")
    if not isinstance(stored, dict):
        return None
    try:
        if int(stored.get("rev")) != int(rep.get("versions_rev") or 0):
            return None
    except (TypeError, ValueError):
        return None
    if stored.get("current_version_id") != rep.get("current_version_id"):
        return None
    return {
        "current_label": stored.get("current_label"),
        "version_count": int(stored.get("version_count") or 0),
    }


def refresh_version_summary(
    repo, *, tenant_id: str, asset_id: str, rep_id: str, attempts: int = 3
) -> dict | None:
    """Recompute and store a representation's version summary.

    Written only if META still holds the revision and current version it was computed
    at, so a summary on META always describes the rows of that revision. Best-effort:
    a failure is logged and returns ``None``; the summary stays hidden (its revision no
    longer matches) until the next refresh or asset read repairs it.
    """
    try:
        for _ in range(attempts):
            current = repo.get_representation(tenant_id, asset_id, rep_id)
            if not current or not current.get("current_version_id"):
                return None
            rev = int(current.get("versions_rev") or 0)
            summary = version_summary(
                repo.list_representation_versions(tenant_id, asset_id, rep_id),
                current["current_version_id"],
                rev,
            )
            if repo.set_version_summary(
                tenant_id,
                asset_id,
                rep_id,
                summary,
                expected_rev=rev,
                expected_current_version_id=current["current_version_id"],
            ):
                return summary
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "version summary not refreshed",
            extra={"asset_id": asset_id, "representation_id": rep_id, "error": str(exc)},
        )
    return None


def version_listing(
    current: dict,
    versions: list[dict],
    live_rows: list[dict],
    derivatives: dict[str, list[dict]] | None = None,
) -> dict:
    """The version list a client renders: every version, labelled, in storage order.

    Each row carries ``version_id``, ``label``, ``object_version_id`` (from the location
    it captured), ``restorable``, ``imported`` / ``late`` when so, and what was produced
    from it. ``current_version_id`` names the current one; ``current_detail`` adds the
    live object version and when the same bytes were last seen (``touched``).
    """
    derivatives = derivatives or {}
    current_id = current.get("current_version_id")
    rows = []
    for row in labelled(versions):
        enriched = {k: v for k, v in row.items() if k not in _STRIPPED}
        enriched.setdefault("restorable", True)
        enriched["current"] = row.get("version_id") == current_id
        vid = next(
            (
                loc["object_version_id"]
                for loc in row.get("component_locations") or []
                if loc.get("object_version_id")
            ),
            None,
        )
        if vid:
            enriched["object_version_id"] = vid
        produced = derivatives.get(row.get("version_id"))
        if produced:
            enriched["derivatives"] = produced
        rows.append(enriched)
    live_locations = [
        r
        for r in live_rows
        if r.get("entity_type") == "location" and r.get("storage_status") != "superseded"
    ]
    current_detail = {
        "version_id": current_id,
        "label": next((r["label"] for r in rows if r.get("version_id") == current_id), None),
        "derivatives": derivatives.get(current_id),
        "object_version_id": next(
            (loc["object_version_id"] for loc in live_locations if loc.get("object_version_id")),
            None,
        ),
        "last_seen_at": current.get("last_seen_at"),
        "last_seen_object_version_id": current.get("last_seen_object_version_id"),
        "size_bytes": current.get("size_bytes"),
        "updated_at": current.get("updated_at"),
    }
    listing = {
        "current_version_id": current_id,
        "current_detail": {k: v for k, v in current_detail.items() if v is not None},
        "versions": rows,
    }
    if current.get("version_retention"):
        listing["retention"] = current["version_retention"]
    return listing


# ---------------------------------------------------------------------------
# Storage events and retention
# ---------------------------------------------------------------------------


def remove_object_version(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    rep_id: str,
    location: dict,
    object_version_id: str,
) -> dict:
    """Follow storage permanently removing one object version.

    Every version row whose captured location is that object version at this uri is
    marked ``restorable: false`` with ``removed_at``; the row stays so derivatives and
    metadata stay labelled. When the removed version is the one the live location
    serves, ``current_removed`` reports it: the catalog does not guess which bytes
    storage serves now, the next storage event for the key registers them.
    """
    now = utc_iso()
    uri = location.get("uri")
    marked: list[str] = []
    for row in repo.list_representation_versions(tenant_id, asset_id, rep_id):
        hit = any(
            loc.get("object_version_id") == object_version_id and loc.get("uri") == uri
            for loc in row.get("component_locations") or []
        )
        if not hit:
            continue
        if row.get("restorable") is not False:
            repo.update_representation_version(
                tenant_id,
                asset_id,
                rep_id,
                row["version_id"],
                {"restorable": False, "removed_at": now},
            )
        marked.append(row["version_id"])
    return {
        "marked": marked,
        "current_removed": location.get("object_version_id") == object_version_id,
    }


def retention_limit(req_retention, env: dict | None = None) -> int:
    """Source versions to keep, current included; 0 = unlimited."""
    import os  # noqa: PLC0415

    if req_retention is not None and getattr(req_retention, "max_versions", None) is not None:
        return int(req_retention.max_versions)
    env = os.environ if env is None else env
    try:
        return int(env.get("ASSET_VERSIONS_DEFAULT_MAX", 10))
    except (TypeError, ValueError):
        return 10


def prune_source_versions(
    repo, *, tenant_id: str, asset_id: str, rep_id: str, max_versions: int
) -> dict:
    """Keep the newest ``max_versions`` versions of a source representation, the
    current one always.

    Derived representations follow their source: their slot for a pruned version
    goes with it. Only catalog rows are removed; no customer object or object version
    is ever deleted. Returns ``{pruned: [version_id...], derived: {rep_id:
    [version_id...]}, removed_rows: [...]}``; the removed rows let the caller delete
    managed bytes nothing else names (:func:`orphaned_managed_uris`).
    """
    if max_versions <= 0:
        return {"pruned": [], "derived": {}, "removed_rows": []}
    current = repo.get_representation(tenant_id, asset_id, rep_id) or {}
    current_id = current.get("current_version_id")
    ordered = labelled(repo.list_representation_versions(tenant_id, asset_id, rep_id))
    # The current version is kept whatever its position; the newest others fill the rest.
    others = [r for r in ordered if r.get("version_id") != current_id]
    keep = max(0, max_versions - 1)
    doomed = others[: max(0, len(others) - keep)]
    pruned = [r["version_id"] for r in doomed]
    for row in doomed:
        repo.delete_representation_version(tenant_id, asset_id, rep_id, row)
    if pruned:
        # Pruning the oldest rows moves every label down.
        refresh_version_summary(repo, tenant_id=tenant_id, asset_id=asset_id, rep_id=rep_id)

    derived: dict[str, list[str]] = {}
    removed_rows: list[dict] = list(doomed)
    if pruned:
        pruned_set = set(pruned)
        for rep in repo.list_representations(tenant_id, asset_id):
            other = rep.get("representation_id")
            if not other or other == rep_id:
                continue
            if (rep.get("derived_from") or {}).get("representation_id") != rep_id:
                continue
            gone = []
            for slot in repo.list_derivative_slots(tenant_id, asset_id, other):
                if slot.get("source_version_id") in pruned_set:
                    repo.delete_derivative_slot(
                        tenant_id, asset_id, other, slot["source_version_id"]
                    )
                    gone.append(slot["source_version_id"])
                    removed_rows.append(slot)
            if gone:
                derived[other] = gone
    return {"pruned": pruned, "derived": derived, "removed_rows": removed_rows}


def orphaned_managed_uris(
    repo, *, tenant_id: str, asset_id: str, pruned_rows: list[dict], managed_bucket: str
) -> list[str]:
    """Managed derivative bytes that only the pruned rows named.

    Only ``origin: managed`` locations in ``managed_bucket`` (the Derived bucket) are
    candidates: customer objects are never deleted.
    """
    if not managed_bucket or not pruned_rows:
        return []
    prefix = f"s3://{managed_bucket}/"
    candidates = {
        loc["uri"]
        for row in pruned_rows
        for loc in row.get("component_locations") or []
        if loc.get("origin") == "managed" and str(loc.get("uri") or "").startswith(prefix)
    }
    if not candidates:
        return []
    return sorted(candidates - repo.uris_named_on_asset(tenant_id, asset_id))
