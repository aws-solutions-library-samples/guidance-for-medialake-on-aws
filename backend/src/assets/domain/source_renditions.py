"""Source renditions: the renditions a connector observed for a watched source's asset.

A rendition is a structural model, not a purpose: a representation with a
``source_rendition`` block, ``produced_by.kind`` ``source_observation`` (or
``derived_source`` on a derived asset), the typed technical shape and provider facts.
Every reader that treats renditions differently asks :func:`is_rendition`; none tests a
purpose for it.

This module owns every derivation the renditions route needs, so the connector only
ever sends external ids: representation ids, roles, URI tokens, the rendition purpose
invariants, the identity rendition and each rendition's entry component.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping, Sequence

from domain.purposes import UnknownPurposeError, parse_purposes
from domain.roles import Role, component_id_for

#: Every rendition's representation id starts with this, so rendition rows have their
#: own key range (``REP#rep-rend-``).
SOURCE_RENDITION_REP_PREFIX = "rep-rend-"

SOURCE_ORIGINAL = "source/original"
PROXY_VIEWING = "proxy/viewing"
PROXY_WEB = "proxy/web"
PROXY_AUDIO = "proxy/audio"

#: The only purposes a rendition may carry: it is the source's own media, never
#: something Media Lake derived (no ``master/*``, ``stem/*``, ``still/*``, ``text/*``,
#: ``analysis/*``).
RENDITION_PURPOSES = frozenset({SOURCE_ORIGINAL, PROXY_VIEWING, PROXY_WEB, PROXY_AUDIO})
#: Each held by at most one rendition of a snapshot.
DELIVERY_PURPOSES = (PROXY_VIEWING, PROXY_WEB, PROXY_AUDIO)
#: Held by the playing rendition, and only by it.
PLAYING_PURPOSES = frozenset({PROXY_VIEWING, PROXY_AUDIO})

STATE_GROWING = "growing"
STATE_STOPPED = "stopped"
STATE_DESCRIPTIVE = "descriptive"

#: The component kinds a rendition's parts may be; the slot is the kind.
COMPONENT_KINDS = ("video", "audio", "subtitle", "data")

_ROLE_DISCRIMINATOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_MAX_DISCRIMINATOR = 64
#: The source-asset-location contract's token rule.
_URI_TOKEN = re.compile(r"^[a-z0-9._~-]{1,128}$")


class RenditionPurposesInvalid(ValueError):
    """A snapshot whose purposes break a rendition invariant (400 ``RENDITION_PURPOSES_INVALID``)."""


def _sha256(material: str) -> str:
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def is_rendition(rep: Mapping | None) -> bool:
    """Whether a representation row (or response) is a source rendition."""
    if not rep:
        return False
    return bool(rep.get("source_rendition") or rep.get("sourceRendition"))


def is_rendition_id(representation_id: str | None) -> bool:
    return bool(representation_id) and str(representation_id).startswith(
        SOURCE_RENDITION_REP_PREFIX
    )


def rendition_representation_id(tenant_id: str, asset_id: str, external_id: str) -> str:
    """``rep-rend-`` + 20 hex of SHA-256 over ``tenant``, ``asset`` and the external id."""
    if not tenant_id or not asset_id or not external_id:
        raise ValueError("tenant_id, asset_id and external_id are required")
    return SOURCE_RENDITION_REP_PREFIX + _sha256(f"{tenant_id}\n{asset_id}\n{external_id}")[:20]


def rendition_role(kind: str, external_id: str) -> str:
    """``{kind}.{discriminator}``: the external id when it fits the role rule, else hashed."""
    if kind not in COMPONENT_KINDS:
        raise ValueError(f"component kind must be one of {', '.join(COMPONENT_KINDS)}")
    if len(external_id) <= _MAX_DISCRIMINATOR and _ROLE_DISCRIMINATOR.match(external_id):
        discriminator = external_id
    else:
        discriminator = "x" + _sha256(external_id)[:16]
    return str(Role.parse(f"{kind}.{discriminator}"))


def rendition_component_id(representation_id: str, kind: str, external_id: str) -> str:
    return component_id_for(representation_id, rendition_role(kind, external_id))


def rendition_token(external_id: str) -> str:
    """The URI token of an external id: itself when it fits the token rule, else ``x-`` + 32 hex."""
    if _URI_TOKEN.match(external_id):
        return external_id
    return "x-" + _sha256(external_id)[:32]


def check_rendition_purposes(
    renditions: Sequence[Mapping], playing_external_id: str | None
) -> None:
    """Enforce the rendition purpose invariants over one snapshot.

    Each rendition mapping names ``external_id``, ``state`` and ``purposes``.

    1. Only ``source/original``, ``proxy/viewing``, ``proxy/web`` and ``proxy/audio``.
    2. ``proxy/viewing``, ``proxy/web`` and ``proxy/audio`` are each held by at most one rendition.
    3. ``proxy/viewing`` (or ``proxy/audio``) is held by the playing rendition and only by
       it; a snapshot without a playing rendition carries neither.
    4. A descriptive rendition carries no purpose (an empty set is allowed for renditions).
    5. ``source/original`` only on a media-bearing rendition (follows from 4).

    Raises:
        RenditionPurposesInvalid: naming the rendition and the rule.
    """
    holders: dict[str, list[str]] = {purpose: [] for purpose in DELIVERY_PURPOSES}
    for rendition in renditions:
        external_id = str(rendition.get("external_id"))
        purposes = list(rendition.get("purposes") or [])
        try:
            parse_purposes(purposes)
        except UnknownPurposeError as exc:
            raise RenditionPurposesInvalid(f"rendition {external_id!r}: {exc}") from exc
        if len(set(purposes)) != len(purposes):
            raise RenditionPurposesInvalid(f"rendition {external_id!r} names a purpose twice")
        refused = sorted(set(purposes) - RENDITION_PURPOSES)
        if refused:
            raise RenditionPurposesInvalid(
                f"rendition {external_id!r} may not carry {', '.join(refused)}: a rendition is "
                "the source's own media; register a derived file through the representation route"
            )
        state = rendition.get("state")
        if state == STATE_DESCRIPTIVE and purposes:
            raise RenditionPurposesInvalid(
                f"rendition {external_id!r} is descriptive (it holds no media) and carries no purpose"
            )
        playing = playing_external_id is not None and external_id == playing_external_id
        held = PLAYING_PURPOSES & set(purposes)
        if held and not playing:
            raise RenditionPurposesInvalid(
                f"rendition {external_id!r} is not the playing rendition and may not carry "
                f"{', '.join(sorted(held))}"
            )
        if playing and state != STATE_DESCRIPTIVE and not held:
            raise RenditionPurposesInvalid(
                f"rendition {external_id!r} is the playing rendition and carries proxy/viewing "
                "(proxy/audio when it has no video)"
            )
        for purpose in DELIVERY_PURPOSES:
            if purpose in purposes:
                holders[purpose].append(external_id)
    for purpose, ids in holders.items():
        if len(ids) > 1:
            raise RenditionPurposesInvalid(
                f"{purpose} is held by more than one rendition ({', '.join(ids)})"
            )


def _end(rendition: Mapping) -> int:
    end = (rendition.get("timerange") or {}).get("end")
    try:
        return int(end) if end is not None else -1
    except (TypeError, ValueError):
        return -1


def identity_rendition(
    renditions: Iterable[Mapping], playing_external_id: str | None
) -> Mapping | None:
    """The rendition the asset's identity location sits on.

    The playing rendition, else the first media-bearing one by (not growing, latest
    end first, external id); a descriptive rendition only when nothing holds media.
    """
    candidates = [r for r in renditions if r.get("status", "active") != "removed"]
    if playing_external_id is not None:
        for rendition in candidates:
            if rendition.get("external_id") == playing_external_id:
                return rendition
    if not candidates:
        return None
    return min(
        candidates,
        key=lambda r: (
            r.get("state") == STATE_DESCRIPTIVE,
            r.get("state") != STATE_GROWING,
            -_end(r),
            str(r.get("external_id")),
        ),
    )


def _component_external_id(component: Mapping) -> str | None:
    if component.get("external_id") is not None:
        return str(component["external_id"])
    nested = component.get("source_rendition") or {}
    return None if nested.get("external_id") is None else str(nested["external_id"])


def _role_of(component: Mapping) -> str:
    if component.get("role"):
        return str(component["role"])
    external_id = _component_external_id(component)
    if external_id and component.get("kind") in COMPONENT_KINDS:
        return rendition_role(str(component["kind"]), external_id)
    return ""


def entry_component(rendition_external_id: str, components: Sequence[Mapping]) -> Mapping | None:
    """The rendition's entry component: what a ``components: primary`` resolve reports.

    The component whose external id equals the rendition's (muxed, orphan), else the
    first ``video`` component in role order, else the first component in role order.
    Accepts request components (``external_id``) and stored rows
    (``source_rendition.external_id``).
    """
    if not components:
        return None
    for component in components:
        if _component_external_id(component) == rendition_external_id:
            return component
    ordered = sorted(components, key=_role_of)
    for component in ordered:
        if component.get("kind") == "video":
            return component
    return ordered[0]


# --- writing a snapshot (the renditions route) -------------------------------
#
# The route parses and authorises; everything it decides about rows is here, pure, so the
# whole algorithm is testable without a table. Rows are addressed by a ``RowKey`` (never
# by a sort key: ``infra/keys.py`` turns one into a key):
#
# * ``("rep", rep_id)``                        a representation META
# * ``("comp", rep_id, comp_id)``              a component
# * ``("loc", rep_id, comp_id, loc_id)``       a location

#: A snapshot's ``produced_by.kind`` on a watched source's asset, and on a derived asset
#: whose own store Source was attached (decided from the core, never from the body).
PRODUCED_BY_SOURCE_OBSERVATION = "source_observation"
PRODUCED_BY_DERIVED_SOURCE = "derived_source"
RENDITION_STRUCTURE = "multi_track_package"

#: The asset's provenance stamp: on the identity rendition only (moved from the retired
#: intake representation by the first snapshot).
STAMP_ATTRIBUTES = ("provenance", "group_key", "generated_by")

#: DynamoDB's ``TransactWriteItems`` limit.
MAX_TRANSACTION_ITEMS = 100
#: Per-row caps (compact JSON bytes), far under the 400 KB item limit.
MAX_META_BYTES = 64 * 1024
MAX_PART_BYTES = 4 * 1024

#: Never compared: keys, bookkeeping, and the observation time (a snapshot that differs
#: only in when it was observed changes no row).
_UNCOMPARED = frozenset(
    {"PK", "SK", "GSI1PK", "GSI1SK", "entity_type", "tenant_id", "updated_at", "observed_at"}
)

RowKey = tuple


class SnapshotInvalid(ValueError):
    """A snapshot the route refuses (400, ``code`` names it)."""

    def __init__(self, message: str, *, code: str = "VALIDATION_ERROR") -> None:
        super().__init__(message)
        self.code = code


class SnapshotTooLarge(ValueError):
    """Over the transaction or a row cap (413 ``SOURCE_RENDITIONS_TOO_LARGE``)."""


def rep_key(rep_id: str) -> RowKey:
    return ("rep", rep_id)


def comp_key(rep_id: str, comp_id: str) -> RowKey:
    return ("comp", rep_id, comp_id)


def loc_key(rep_id: str, comp_id: str, loc_id: str) -> RowKey:
    return ("loc", rep_id, comp_id, loc_id)


def row_key(row: Mapping) -> RowKey | None:
    """The key of a stored ``REP#`` row, from its id attributes."""
    kind = row.get("entity_type")
    rep_id = row.get("representation_id")
    if not rep_id:
        return None
    if kind == "representation":
        return rep_key(str(rep_id))
    if kind == "component" and row.get("component_id"):
        return comp_key(str(rep_id), str(row["component_id"]))
    if kind == "location" and row.get("component_id") and row.get("location_id"):
        return loc_key(str(rep_id), str(row["component_id"]), str(row["location_id"]))
    return None


def _plain(value):
    """A stored value in comparable form: ``Decimal`` to int/float, recursively."""
    from decimal import Decimal

    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    return value


def _comparable(row: Mapping) -> dict:
    out = {k: _plain(v) for k, v in row.items() if k not in _UNCOMPARED and v is not None}
    nested = out.get("source_rendition")
    if isinstance(nested, dict):
        out["source_rendition"] = {k: v for k, v in nested.items() if k != "observed_at"}
    return out


def _row_bytes(row: Mapping) -> int:
    import json

    return len(json.dumps(_plain(row), separators=(",", ":"), default=str).encode("utf-8"))


def is_rendition_location(location: Mapping) -> bool:
    """A rendition's own location (never an identity): it carries ``rendition_external_id``."""
    return bool(location.get("rendition_external_id"))


# --- the stored side -----------------------------------------------------------------------


class StoredRows:
    """The asset's ``REP#`` rows as the route reads them (step 4)."""

    def __init__(self, rows: Iterable[Mapping], *, source_ref: str | None) -> None:
        from domain.source_location import SourceLocationInvalid, parse_source_uri

        self.rows: dict[RowKey, dict] = {}
        for row in rows:
            key = row_key(row)
            if key is not None:
                self.rows[key] = dict(row)
        self.identity_key: RowKey | None = None
        candidates: list[RowKey] = []
        for key, row in self.rows.items():
            if key[0] != "loc" or row.get("provider") != "source" or is_rendition_location(row):
                continue
            try:
                _, ref = parse_source_uri(str(row.get("uri") or ""))
            except SourceLocationInvalid:
                continue
            if source_ref and ref == source_ref:
                candidates.append(key)
        # One identity location per asset; prefer the one already marked (after a move).
        candidates.sort(key=lambda k: (not self.rows[k].get("identity"), k))
        if candidates:
            self.identity_key = candidates[0]
        self.intake_rep_id: str | None = None
        if self.identity_key is not None:
            holder = self.rows.get(rep_key(self.identity_key[1]))
            if holder is not None and not is_rendition(holder):
                self.intake_rep_id = self.identity_key[1]

    @property
    def identity_location(self) -> dict | None:
        return None if self.identity_key is None else self.rows[self.identity_key]

    def rendition_ids(self) -> list[str]:
        return sorted(
            key[1] for key, row in self.rows.items() if key[0] == "rep" and is_rendition(row)
        )

    def rows_of(self, rep_id: str) -> dict[RowKey, dict]:
        return {key: row for key, row in self.rows.items() if key[1] == rep_id}

    def stamp(self) -> dict:
        """The stamp attributes of the representation holding the identity location."""
        if self.identity_key is None:
            return {}
        holder = self.rows.get(rep_key(self.identity_key[1])) or {}
        return {name: holder[name] for name in STAMP_ATTRIBUTES if holder.get(name) is not None}


# --- the desired side ----------------------------------------------------------------------


class Plan:
    """The rows a snapshot wants (step 5)."""

    def __init__(self) -> None:
        self.rows: dict[RowKey, dict] = {}
        self.rep_ids: dict[str, str] = {}  # external id -> representation id
        self.identity_rep_id: str | None = None
        self.identity_key: RowKey | None = None
        self.playing_rep_id: str | None = None

    def rows_of(self, rep_id: str) -> dict[RowKey, dict]:
        return {key: row for key, row in self.rows.items() if key[1] == rep_id}


def _map_entries(technical: dict, comp_ids: Mapping[str, str], rendition_id: str) -> dict:
    """Replace each entry's ``component_external_id`` with the computed ``component_id``."""
    out = dict(technical or {})

    def _one(entry: object, field: str) -> object:
        if not isinstance(entry, dict):
            return entry
        if "component_id" in entry:
            raise SnapshotInvalid(
                f"rendition {rendition_id!r} {field}: component_id is computed by the route; "
                "send component_external_id"
            )
        item = dict(entry)
        external = item.pop("component_external_id", None)
        if external is not None:
            if external not in comp_ids:
                raise SnapshotInvalid(
                    f"rendition {rendition_id!r} {field}.component_external_id {external!r} "
                    "is not a component of this rendition"
                )
            item["component_id"] = comp_ids[external]
        return item

    if isinstance(out.get("video"), dict):
        out["video"] = _one(out["video"], "technical.video")
    for name in ("audio", "text"):
        if isinstance(out.get(name), list):
            out[name] = [_one(e, f"technical.{name}[{i}]") for i, e in enumerate(out[name])]
    return out


def plan_rows(
    snapshot: Mapping,
    *,
    tenant_id: str,
    asset_id: str,
    stored: StoredRows,
    produced_by_kind: str,
    connector_id: str,
    now_iso: str,
) -> Plan:
    """Build the desired rows of a validated snapshot (step 5).

    ``snapshot`` is the request in snake_case with every ``provider_facts`` already
    normalised by the registry. Raises :class:`SnapshotInvalid` (an entry naming a
    component the rendition lacks, a caller-sent ``component_id``, a bad technical
    block), ``TechnicalInvalid`` / ``ProviderFactsInvalid`` from the shape, and
    :class:`SnapshotTooLarge` when a row is over its cap.
    """
    from domain.purposes import order_purposes
    from domain.roles import location_id_for
    from domain.source_location import SOURCE_PROVIDER, rendition_uri
    from domain.technical import validate_technical

    plan = Plan()
    store = str(snapshot["store"])
    source_ref = str(snapshot["source_ref"])
    endpoint = str(snapshot["endpoint"])
    playing = snapshot.get("playing_external_id")
    produced_by = {"kind": produced_by_kind, "connector_id": connector_id}

    for rendition in snapshot["renditions"]:
        external_id = str(rendition["external_id"])
        rep_id = rendition_representation_id(tenant_id, asset_id, external_id)
        plan.rep_ids[external_id] = rep_id
        comp_ids: dict[str, str] = {}
        for component in rendition["components"]:
            comp_external = str(component["external_id"])
            kind = str(component["kind"])
            comp_id = rendition_component_id(rep_id, kind, comp_external)
            comp_ids[comp_external] = comp_id
            comp_row: dict = {
                "representation_id": rep_id,
                "component_id": comp_id,
                "kind": kind,
                "role": rendition_role(kind, comp_external),
                "layout": "single",
                "status": "active",
                "connector_id": connector_id,
                "source_rendition": {"external_id": comp_external},
                "updated_at": now_iso,
            }
            if component.get("format"):
                comp_row["format"] = component["format"]
            if component.get("provider_facts"):
                comp_row["source_rendition"]["provider_facts"] = component["provider_facts"]
            plan.rows[comp_key(rep_id, comp_id)] = comp_row
            uri = rendition_uri(store, source_ref, external_id, comp_external)
            loc_id = location_id_for(comp_id, SOURCE_PROVIDER, uri)
            locator = {"sourceRef": source_ref, "externalId": external_id, "endpoint": endpoint}
            if comp_external != external_id:
                locator["componentExternalId"] = comp_external
            plan.rows[loc_key(rep_id, comp_id, loc_id)] = {
                "representation_id": rep_id,
                "component_id": comp_id,
                "location_id": loc_id,
                "provider": SOURCE_PROVIDER,
                "uri": uri,
                "locator": locator,
                "rendition_external_id": external_id,
                "storage_class": "STANDARD",
                "storage_status": "available",
                "connector_id": connector_id,
                "updated_at": now_iso,
            }
        technical = _map_entries(rendition.get("technical") or {}, comp_ids, external_id)
        technical = validate_technical(technical, comp_ids.values())
        nested: dict = {
            "external_id": external_id,
            "state": rendition["state"],
            "observed_at": snapshot["observed_at"],
            "playing": playing is not None and external_id == playing,
            "playback_ref": rendition.get("playback_ref") or external_id,
        }
        for name in ("label", "description", "created_at", "updated_at", "provider_facts"):
            if rendition.get(name) is not None:
                nested[name] = rendition[name]
        timerange = {k: v for k, v in (rendition.get("timerange") or {}).items() if v is not None}
        if timerange:
            nested["timerange"] = timerange
        plan.rows[rep_key(rep_id)] = {
            "representation_id": rep_id,
            "asset_id": asset_id,
            "purposes": order_purposes(rendition.get("purposes") or []),
            "structure": RENDITION_STRUCTURE,
            "technical": technical,
            "produced_by": dict(produced_by),
            "status": "active",
            "version": 1,
            "connector_id": connector_id,
            "source_rendition": nested,
            "updated_at": now_iso,
        }
        if nested["playing"]:
            plan.playing_rep_id = rep_id

    identity = identity_rendition(snapshot["renditions"], playing)
    stored_identity = stored.identity_location
    if identity is not None and stored_identity is not None:
        external_id = str(identity["external_id"])
        rep_id = plan.rep_ids[external_id]
        plan.identity_rep_id = rep_id
        entry = entry_component(external_id, identity["components"])
        comp_id = rendition_component_id(rep_id, str(entry["kind"]), str(entry["external_id"]))
        provider = str(stored_identity.get("provider") or SOURCE_PROVIDER)
        uri = str(stored_identity["uri"])
        loc_id = location_id_for(comp_id, provider, uri)
        copy = {
            k: v for k, v in stored_identity.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")
        }
        copy.update(
            {
                "representation_id": rep_id,
                "component_id": comp_id,
                "location_id": loc_id,
                "identity": True,
            }
        )
        plan.identity_key = loc_key(rep_id, comp_id, loc_id)
        plan.rows[plan.identity_key] = copy
        plan.rows[rep_key(rep_id)].update(stored.stamp())

    for key, row in plan.rows.items():
        cap = MAX_META_BYTES if key[0] == "rep" else MAX_PART_BYTES
        size = _row_bytes(row)
        if size > cap:
            raise SnapshotTooLarge(
                f"a {('representation' if key[0] == 'rep' else 'component or location')} row of "
                f"{key[1]} is {size} bytes; at most {cap} are stored"
            )
    return plan


# --- the diff ------------------------------------------------------------------------------


class Diff:
    """What one write changes (step 6), and the event's five lists."""

    def __init__(self) -> None:
        self.puts: dict[RowKey, dict] = {}
        self.deletes: set[RowKey] = set()
        #: Deferred first when the transaction is over its limit.
        self.purge_deletes: set[RowKey] = set()
        #: The stored identity location's key and its ``updated_at`` (None: absent) when
        #: it moves; its new row is in ``puts`` under ``identity_put``.
        self.identity_delete: tuple[RowKey, str | None] | None = None
        self.identity_put: RowKey | None = None
        #: The identity row rewritten in place (same key), conditional like the delete.
        self.identity_update: tuple[RowKey, str | None] | None = None
        self.added: list[str] = []
        self.updated: list[str] = []
        self.removed: list[str] = []
        self.restored: list[str] = []
        self.purged: list[str] = []
        self.retired_intake_id: str | None = None

    @property
    def changed(self) -> bool:
        return bool(
            self.puts or self.deletes or self.purge_deletes or self.identity_delete is not None
        )

    def item_count(self) -> int:
        """Transaction items: the core, every put and delete, and the identity pointer."""
        moves = 0
        if self.identity_delete is not None:
            moves = 2  # the delete of the old row and the LOCPTR put
        return 1 + len(self.puts) + len(self.deletes) + len(self.purge_deletes) + moves

    def defer_purges(self) -> None:
        self.purge_deletes = set()
        self.purged = []


def diff_rows(
    stored: StoredRows,
    plan: Plan,
    *,
    now_iso: str,
    now_epoch: float,
    legal_hold: bool,
    retention_days: int | None = None,
) -> Diff:
    """Diff the desired rows against the stored ones (step 6).

    add, update, restore, remove, drop and purge defines them; the
    identity move and the intake retire (step 8). Removed renditions follow the asset
    trash hold (:data:`domain.services.ASSET_TRASH_RETENTION_DAYS`) and are never purged
    under ``legal_hold``.
    """
    from domain.services import ASSET_TRASH_RETENTION_DAYS, trash_hold_elapsed

    days = ASSET_TRASH_RETENTION_DAYS if retention_days is None else retention_days
    diff = Diff()
    stored_rendition_ids = set(stored.rendition_ids())
    desired_rep_ids = set(plan.rep_ids.values())
    identity_keys = {k for k in (stored.identity_key, plan.identity_key) if k is not None}

    def _put_if_changed(key: RowKey, row: dict) -> bool:
        current = stored.rows.get(key)
        if current is not None and _comparable(current) == _comparable(row):
            return False
        diff.puts[key] = row
        return True

    for rep_id in sorted(desired_rep_ids):
        desired = plan.rows_of(rep_id)
        current = stored.rows.get(rep_key(rep_id))
        changed = False
        for key, row in desired.items():
            if key in identity_keys:
                continue
            changed = _put_if_changed(key, row) or changed
        # Drop what the provider no longer reports for an active rendition: components
        # and their rendition locations (the identity location moves, never drops).
        for key in stored.rows_of(rep_id):
            if key not in desired and key not in identity_keys:
                diff.deletes.add(key)
                changed = True
        if current is None:
            diff.added.append(rep_id)
        elif current.get("status") == "removed":
            diff.restored.append(rep_id)
        elif changed:
            diff.updated.append(rep_id)

    for rep_id in sorted(stored_rendition_ids - desired_rep_ids):
        rows = stored.rows_of(rep_id)
        meta = rows[rep_key(rep_id)]
        removed_at = meta.get("removed_at") if meta.get("status") == "removed" else now_iso
        if trash_hold_elapsed(
            removed_at, now_epoch=now_epoch, legal_hold=legal_hold, retention_days=days
        ):
            diff.purge_deletes.update(k for k in rows if k not in identity_keys)
            diff.purged.append(rep_id)
            continue
        if meta.get("status") == "removed":
            continue
        diff.removed.append(rep_id)
        for key, row in rows.items():
            if key[0] in ("rep", "comp"):
                diff.puts[key] = {
                    **{k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK")},
                    "status": "removed",
                    "removed_at": now_iso,
                    "updated_at": now_iso,
                }

    # The identity location: moved (delete + put + pointer) or rewritten in place.
    if plan.identity_key is not None and stored.identity_key is not None:
        old = stored.rows[stored.identity_key]
        expected = old.get("updated_at")
        new_row = plan.rows[plan.identity_key]
        if plan.identity_key != stored.identity_key:
            diff.identity_delete = (
                stored.identity_key,
                None if expected is None else str(expected),
            )
            diff.identity_put = plan.identity_key
            diff.puts[plan.identity_key] = new_row
            if plan.identity_rep_id and plan.identity_rep_id not in (
                diff.added + diff.restored + diff.updated
            ):
                diff.updated.append(plan.identity_rep_id)
        elif _comparable(old) != _comparable(new_row):
            diff.identity_update = (
                stored.identity_key,
                None if expected is None else str(expected),
            )
            diff.puts[plan.identity_key] = new_row

    # Retire the intake representation on the first snapshot: its META and component
    # (its location is the identity row, moved above).
    if stored.intake_rep_id is not None and stored.intake_rep_id not in desired_rep_ids:
        diff.retired_intake_id = stored.intake_rep_id
        for key in stored.rows_of(stored.intake_rep_id):
            if key not in identity_keys:
                diff.deletes.add(key)

    # One operation per item: a purge or drop never also deletes a row being written.
    diff.deletes -= set(diff.puts)
    diff.purge_deletes -= set(diff.puts) | diff.deletes
    diff.updated = [r for r in diff.updated if r not in diff.added and r not in diff.restored]
    return diff


# --- other writers refused -------------------------------------------------

#: A rendition representation, component or rendition location is written only by the
#: renditions route; every other writer answers this (409).
SOURCE_RENDITION_READ_ONLY = "SOURCE_RENDITION_READ_ONLY"
READ_ONLY_MESSAGE = "This is a source rendition, written only by the source's connector"
RENDITION_PRODUCED_BY_KINDS = frozenset(
    {PRODUCED_BY_SOURCE_OBSERVATION, PRODUCED_BY_DERIVED_SOURCE}
)


class RenditionReadOnly(ValueError):
    """A writer other than the renditions route acted on a rendition (409)."""


def is_rendition_representation(representation_id: str | None, rep: Mapping | None = None) -> bool:
    """Whether an existing representation is a rendition: by its id, its block or its producer."""
    if is_rendition_id(representation_id) or is_rendition(rep):
        return True
    kind = ((rep or {}).get("produced_by") or {}).get("kind")
    return kind in RENDITION_PRODUCED_BY_KINDS


def declares_rendition(
    representation_id: str | None, produced_by_kind: str | None, *, has_block: bool = False
) -> bool:
    """Whether a NEW representation request declares itself a rendition (refused, 400)."""
    return (
        is_rendition_id(representation_id)
        or produced_by_kind in RENDITION_PRODUCED_BY_KINDS
        or has_block
    )


# --- readers --------------------------------------------------


def source_renditions_playable(core: Mapping | None, *, now_epoch: float) -> bool:
    """Whether the core's playing rendition may name the playback descriptor.

    The provider's registry entry names a descriptor kind; the snapshot is fresh (within
    twice its writer's ``refresh_interval_seconds``); it was written by the asset's
    current connector; and that connector was not deleted. A closed gate keeps the
    playing rendition resolvable but plays the source URL, so a run that stopped since
    a failing refresh is never pinned, and nothing moves until an adopter writes.
    """
    from datetime import datetime

    from domain import provider_facts

    if not core:
        return False
    summary = core.get("source_renditions") or {}
    if not summary.get("playing_external_id"):
        return False
    if provider_facts.REGISTRY.playback(summary.get("provider")) is None:
        return False
    connector = core.get("connector_id")
    if not connector or summary.get("connector_id") != connector:
        return False
    if core.get("connector_deleted_id") == connector:
        return False
    try:
        observed = datetime.fromisoformat(str(summary.get("observed_at")).replace("Z", "+00:00"))
    except ValueError:
        return False
    if observed.tzinfo is None:
        return False
    interval = int(summary.get("refresh_interval_seconds") or 3600)
    return now_epoch - observed.timestamp() <= 2 * interval


def _ns(value) -> int | None:
    try:
        return None if value is None else int(str(value))
    except ValueError:
        return None


def covered_range(rendition: Mapping, start: int, end: int) -> dict | None:
    """The part of ``[start, end)`` a rendition holds (ns strings), or ``None``.

    A growing rendition is open-ended: it is taken to reach past its last end.
    """
    nested = rendition.get("source_rendition") or rendition
    timerange = nested.get("timerange") or {}
    r_start = _ns(timerange.get("start"))
    if r_start is None:
        return None
    r_end = None if nested.get("state") == STATE_GROWING else _ns(timerange.get("end"))
    low = max(start, r_start)
    high = end if r_end is None else min(end, r_end)
    if high <= low:
        return None
    return {"start": str(low), "end": str(high)}


def covers_range(rendition: Mapping, start: int, end: int) -> bool:
    """Whether a rendition holds all of ``[start, end)`` (open-ended while growing)."""
    covered = covered_range(rendition, start, end)
    return covered is not None and covered == {"start": str(start), "end": str(end)}
