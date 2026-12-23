"""Which assets and representations a node acts on (wire contract C1).

Every asset node takes the same four settings: ``items``, ``scope``, ``purposes`` and
``representation_ids``. :func:`resolve_targets` turns them, and the upstream payload, into
a list of :class:`Target`. :func:`to_items` turns targets or per-item results back into
the one ``items`` output form, so nodes chain without a ``transform`` step.

An item is an asset id string, or ``{asset_id, representation_id?, purposes?, version_id?}``
(snake or camel case).

* ``scope: asset``: the whole asset. An item's ``representation_id`` is ignored.
* ``scope: representations``, per item, the first rule that applies:

  1. config ``representation_ids`` (the ones that belong to the asset; none belonging fails);
  2. config ``purposes``, when the pipeline author set it;
  3. the item's ``representation_id``;
  4. the item's ``purposes``;
  5. the node's built-in ``default_purposes`` (``source/original`` for the tier, download
     and retrieval nodes), never a manifest default, which would look like an author's
     setting.

  A setting the author typed beats what an item carries; an item beats a default. When a
  rule lands on exactly the item's own ``representation_id``, the item's ``version_id`` is
  kept. Nothing resolved raises :class:`TargetResolutionError` (never retried). It is never read
  as "all". A ``purposes`` rule that is given and matches nothing is a failure, not a
  fall-through to the next rule: an unattended step must not act on a wider set than the
  one it was asked for.
* ``version_id`` is carried only with the item's own ``representation_id`` (picked by any rule).

Empty ``items`` reads upstream, in this order: a non-empty ``params.batch.produced``, an
upstream ``items`` that is present, a non-empty ``representations``, the run's subject asset.

Targets are de-duplicated on ``(asset_id, representation_id)``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from medialake_node_core.errors import NodePermanentError

__all__ = ["SCOPES", "Target", "TargetResolutionError", "resolve_targets", "to_items"]

SCOPE_ASSET = "asset"
SCOPE_REPRESENTATIONS = "representations"
SCOPES = (SCOPE_ASSET, SCOPE_REPRESENTATIONS)


class TargetResolutionError(NodePermanentError):
    """The settings and the payload name nothing to act on. Not retried."""


@dataclass(frozen=True)
class Target:
    """One asset and the representations to act on.

    ``representation_ids`` empty means the whole asset (``scope: asset`` without
    expansion). ``version_id`` is set only when ``representation_ids`` is exactly the
    item's own representation and the item named a version.
    """

    asset_id: str
    representation_ids: tuple[str, ...] = ()
    version_id: str | None = None

    def entries(self) -> list[dict[str, str]]:
        """One ``items``-form dict per representation, or one for the bare asset."""
        if not self.representation_ids:
            return [{"asset_id": self.asset_id}]
        out: list[dict[str, str]] = []
        for rep_id in self.representation_ids:
            entry = {"asset_id": self.asset_id, "representation_id": rep_id}
            if self.version_id and len(self.representation_ids) == 1:
                entry["version_id"] = self.version_id
            out.append(entry)
        return out


# ---------------------------------------------------------------------------
# Reading the settings
# ---------------------------------------------------------------------------


def _text_list(value: Any) -> list[str]:
    """A list of non-empty strings from a list, a comma-separated string or nothing."""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    return [str(v).strip() for v in value if str(v).strip()]


def _item_list(value: Any) -> list[Any]:
    """``items`` as a list. A dict is read through its ``produced``/``representations``/
    ``items`` list; a string is JSON, or a single bare asset id."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text[0] in "[{":
            try:
                value = json.loads(text)
            except ValueError as exc:
                raise TargetResolutionError(f"'items' is not valid JSON: {exc}") from exc
        else:
            return [text]
    if isinstance(value, dict):
        for key in ("produced", "representations", "items"):
            if isinstance(value.get(key), list):
                return value[key]
        return [value] if (value.get("asset_id") or value.get("assetId")) else []
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _upstream_items(data: dict[str, Any]) -> list[Any]:
    """The upstream list, then the run's subject asset.

    A ``params.batch.produced`` that is present decides alone: a non-empty list is the
    answer, anything else (empty, ``None``, a dict, JSON text) is nothing; a ``params.batch``
    that is not an object is nothing too. Then the upstream ``items`` when present and not
    ``None``, in any form and even empty (a search that found nothing must not act on the
    run's own asset; one that cannot be read gives no targets). Then a non-empty
    ``representations``. Only when none of those is present does it read the subject.
    """
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    if "batch" in params and not isinstance(params["batch"], dict):
        return []  # a batch of the wrong shape names nothing, never the run's own asset
    batch = params.get("batch") or {}
    if "produced" in batch:
        # A batch says what it produced. Anything but a non-empty list (empty, None, a dict,
        # JSON text) is nothing to act on.
        produced = batch["produced"]
        if produced and isinstance(produced, (list, tuple)):
            return _item_list(produced)
        return []
    if data.get("items") is not None:
        # Given, in whatever form (a list, a dict, JSON text, a number): never the subject.
        try:
            return _item_list(data["items"])
        except TargetResolutionError:
            return []
    listed = _item_list(data.get("representations"))
    if listed:
        return listed
    subject = data.get("subject") if isinstance(data.get("subject"), dict) else {}
    asset_id = data.get("assetId") or data.get("asset_id") or subject.get("assetId")
    if asset_id:
        rep_id = data.get("representationId") or subject.get("representationId")
        return [{"asset_id": asset_id, **({"representation_id": rep_id} if rep_id else {})}]
    return []


@dataclass(frozen=True)
class _Item:
    asset_id: str
    representation_id: str | None
    purposes: tuple[str, ...]
    version_id: str | None


def _parse_item(raw: Any) -> _Item | None:
    if isinstance(raw, str):
        raw = {"asset_id": raw}
    if not isinstance(raw, dict):
        return None
    asset_id = str(raw.get("asset_id") or raw.get("assetId") or "").strip()
    if not asset_id:
        return None
    rep_id = str(raw.get("representation_id") or raw.get("representationId") or "").strip()
    version = str(raw.get("version_id") or raw.get("versionId") or "").strip()
    return _Item(
        asset_id=asset_id,
        representation_id=rep_id or None,
        purposes=tuple(_text_list(raw.get("purposes"))),
        version_id=version or None,
    )


def _rep_id(rep: dict[str, Any]) -> str:
    return str(rep.get("representationId") or rep.get("representation_id") or "")


def _rep_ids_with_purposes(reps: Sequence[dict[str, Any]], wanted: Iterable[str]) -> list[str]:
    wanted_set = set(wanted)
    return [
        _rep_id(r)
        for r in reps
        if _rep_id(r) and wanted_set & {str(p) for p in (r.get("purposes") or [])}
    ]


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------


def resolve_targets(
    config: dict[str, Any],
    data: dict[str, Any],
    assets: Any,
    *,
    default_scope: str = SCOPE_ASSET,
    default_purposes: Sequence[str] = (),
    expand: bool = False,
) -> list[Target]:
    """The targets a node acts on, in first-seen order, de-duplicated (wire contract C1).

    Args:
        config: The node config. Reads ``items``, ``scope``, ``purposes``, ``representation_ids``.
        data: The node input payload (``inputs.data``), read only when ``items`` is not
            given (missing, ``None`` or blank text).
        assets: The ``ctx.assets`` accessor. Only ``list_representations`` is called, and
            only when a rule needs the asset's representations (once per asset).
        default_scope: Used when ``config`` has no ``scope`` (``"representations"`` for
            ``set-storage-tier``, ``request-download`` and ``retrieve-offline-media``).
        default_purposes: Used when ``config`` has no ``purposes`` (``["source/original"]`` for
            those three).
        expand: With ``scope: asset``, give every target all the representation ids of the
            asset instead of none. An asset with no representations then fails the step.

    Returns:
        ``[]`` when ``items`` is given but empty or names no asset (no fallback), or
        when it is not given and the payload names no asset; the node decides whether
        that fails. Otherwise at least one target.

    Raises:
        TargetResolutionError: ``scope`` is not ``asset`` or ``representations``, ``items``
            is not readable, or an item resolves to no representation under
            ``scope: representations``.
        ServiceCallError: reading an asset's representations failed.
    """
    scope = str(config.get("scope") or default_scope).strip().lower()
    if scope not in SCOPES:
        raise TargetResolutionError(f"scope must be one of {SCOPES}; got {scope!r}.")

    # Not given (missing, None, blank text): read the upstream payload. Given but
    # empty, or with no entry naming an asset: nothing, never the run's subject. An
    # ``items`` wired to a search that found nothing must not act on an asset nobody
    # picked.
    given = config.get("items")
    if given is None or (isinstance(given, str) and not given.strip()):
        raw_items = _upstream_items(data or {})
    else:
        raw_items = _item_list(given)
    items = [i for i in (_parse_item(r) for r in raw_items) if i is not None]
    if not items:
        return []

    cache: dict[str, list[dict[str, Any]]] = {}

    def representations(asset_id: str) -> list[dict[str, Any]]:
        if asset_id not in cache:
            cache[asset_id] = assets.list_representations(asset_id)
        return cache[asset_id]

    targets: list[Target] = []
    seen: set[tuple[str, str]] = set()

    if scope == SCOPE_ASSET:
        for item in items:
            if (item.asset_id, "") in seen:
                continue
            seen.add((item.asset_id, ""))
            ids: tuple[str, ...] = ()
            if expand:
                ids = tuple(i for i in (_rep_id(r) for r in representations(item.asset_id)) if i)
                if not ids:
                    raise TargetResolutionError(
                        f"Asset {item.asset_id} has no representations to expand to."
                    )
            targets.append(Target(item.asset_id, ids))
        return targets

    # One order for scope "representations", per item (wire contract C1): what the pipeline
    # author typed beats what an item carries, and an item beats a node's built-in default.
    # 1. the node's representation_ids; 2. the node's purposes; 3. the item's
    # representation_id; 4. the item's purposes; 5. the node's default purposes; 6. fail.
    cfg_rep_ids = _text_list(config.get("representation_ids"))
    cfg_purposes = _text_list(config.get("purposes"))
    defaults = list(default_purposes)
    for item in items:
        chosen: list[str] = []
        version: str | None = None
        if cfg_rep_ids:
            held = {_rep_id(r) for r in representations(item.asset_id)}
            chosen = [i for i in dict.fromkeys(cfg_rep_ids) if i in held]
            if not chosen:
                raise TargetResolutionError(
                    f"Asset {item.asset_id} has no representation among representation_ids "
                    f"{cfg_rep_ids!r}; refusing to fall back to other picks."
                )
        elif cfg_purposes:
            chosen = _rep_ids_with_purposes(representations(item.asset_id), cfg_purposes)
            if not chosen:
                raise TargetResolutionError(
                    f"Asset {item.asset_id} has no representation with purposes {cfg_purposes!r}."
                )
        elif item.representation_id:
            chosen = [item.representation_id]
            version = item.version_id
        elif item.purposes:
            chosen = _rep_ids_with_purposes(representations(item.asset_id), item.purposes)
            if not chosen:
                raise TargetResolutionError(
                    f"Asset {item.asset_id} has no representation with purposes "
                    f"{list(item.purposes)!r}."
                )
        elif defaults:
            chosen = _rep_ids_with_purposes(representations(item.asset_id), defaults)
            if not chosen:
                raise TargetResolutionError(
                    f"Asset {item.asset_id} has no representation with purposes {defaults!r}."
                )
        # A setting that lands on exactly the item's own file keeps the item's version.
        if item.representation_id and chosen == [item.representation_id]:
            version = item.version_id
        if not chosen:
            raise TargetResolutionError(
                f"Nothing picked for asset {item.asset_id}: scope 'representations' needs "
                "representation_ids or purposes in the settings, or a representation_id or "
                "purposes on the item. It is never read as 'all'."
            )
        fresh_ids = tuple(dict.fromkeys(i for i in chosen if (item.asset_id, i) not in seen))
        if not fresh_ids:
            continue
        seen.update((item.asset_id, i) for i in fresh_ids)
        targets.append(Target(item.asset_id, fresh_ids, version if len(fresh_ids) == 1 else None))
    return targets


def to_items(source: Iterable[Any]) -> list[dict[str, Any]]:
    """The ``items`` output form for targets, per-item results or asset ids.

    Accepts :class:`Target` objects, asset id strings, and dicts with ``asset_id`` or
    ``assetId`` (and optionally ``representation_id``, ``version_id``, ``purposes``, in
    either case). Returns ``[{"asset_id", "representation_id"?, "version_id"?,
    "purposes"?}]``, de-duplicated on ``(asset_id, representation_id)`` in first-seen order.
    """
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for source_item in source:
        if isinstance(source_item, Target):
            entries: list[dict[str, Any]] = list(source_item.entries())
        else:
            parsed = _parse_item(source_item)
            if parsed is None:
                continue
            entry: dict[str, Any] = {"asset_id": parsed.asset_id}
            if parsed.representation_id:
                entry["representation_id"] = parsed.representation_id
            if parsed.version_id:
                entry["version_id"] = parsed.version_id
            if parsed.purposes:
                entry["purposes"] = list(parsed.purposes)
            entries = [entry]
        for entry in entries:
            key = (entry["asset_id"], entry.get("representation_id", ""))
            if key not in seen:
                seen.add(key)
                out.append(entry)
    return out
