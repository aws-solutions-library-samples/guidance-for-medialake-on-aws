"""A derived asset: a bounded range of another asset's timeline that is an asset itself.

An hour of a live source, an entry of a schedule, a story a pipeline cut: each is an
ordinary asset of the source's type with a ``DERIVED_FROM`` edge to the source whose
metadata is the **derivation** — how and where it was cut. It is registered through
``POST /assets`` like every other asset, with ``derivedFrom`` in place of a storage
location (it has no object of its own while its source is the only copy; one may be
added later like any other location).

* **Identity** is ``(source asset, ruleId, range.start)``: the same derivation registered
  again is the same asset (``no_op``), and the same identity with a different range is
  refused (``409 DERIVATION_CONFLICT``) — the source's owner never gets two answers for
  one cut. Two rules on one source may start a cut at the same position without
  colliding, because the rule is part of the identity.
* ``method`` says what kind of rule produced it (``interval``, ``schedule``, ``markers``,
  ``analysis`` …) — an open vocabulary the platform records and never interprets.
* The derivation is recorded on the edge and mirrored on the derived asset's core
  (``source_asset_id``, ``derivation``) so a reader needs no edge walk to place the
  asset on its source's timeline.

Nothing here knows what a live source, a store or a connector is: a pipeline node that
finds a story in a recording registers its cut the same way.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from domain.media_timeline import NS_PATTERN, parse_ns

#: Rule ids and methods are URL-safe tokens, like a ``sourceRef``.
TOKEN_PATTERN = r"^[A-Za-z0-9._~-]{1,64}$"
_TOKEN = re.compile(TOKEN_PATTERN)
_NS = re.compile(NS_PATTERN)
#: A provider's own rendition id (``domain.source_renditions``): 1-256 printable characters.
_EXTERNAL_ID = re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")

DERIVATION_CONFLICT = "DERIVATION_CONFLICT"


class DerivationInvalid(ValueError):
    """A derivation that does not describe a cut."""


@dataclass(frozen=True, slots=True)
class Derivation:
    """How and where a derived asset was cut from its source (ns as decimal strings)."""

    source_asset_id: str
    rule_id: str
    method: str
    start: str
    end: str
    label: str | None = None
    entry_id: str | None = None
    #: The source asset's rendition the derived asset was cut from (decision 14):
    #: ``{external_id, representation_id?, label?}``. Parsed with ``external_id`` only;
    #: the route adds the representation id and the label it read. Shown on the
    #: Related tab; never part of the derivation's identity.
    origin_rendition: dict[str, str] | None = field(default=None, compare=False, hash=False)

    def record(self) -> dict[str, Any]:
        """The snake_case map stored on the edge and mirrored on the derived core."""
        out: dict[str, Any] = {
            "rule_id": self.rule_id,
            "method": self.method,
            "start": self.start,
            "end": self.end,
        }
        if self.label:
            out["label"] = self.label
        if self.entry_id:
            out["entry_id"] = self.entry_id
        if self.origin_rendition:
            out["origin_rendition"] = dict(self.origin_rendition)
        return out


def derivation_from(source_asset_id: str, raw: Mapping[str, Any]) -> Derivation:
    """Validate a request's ``derivedFrom`` fields (already snake_case) into a cut."""
    rule_id = str(raw.get("rule_id") or "")
    method = str(raw.get("method") or "")
    if not _TOKEN.match(rule_id):
        raise DerivationInvalid("derivedFrom.ruleId must be a URL-safe token of 1-64 characters")
    if not _TOKEN.match(method):
        raise DerivationInvalid("derivedFrom.method must be a URL-safe token of 1-64 characters")
    rng = raw.get("range") if isinstance(raw.get("range"), Mapping) else {}
    start_raw, end_raw = str(rng.get("start") or ""), str(rng.get("end") or "")
    if not _NS.match(start_raw) or not _NS.match(end_raw):
        raise DerivationInvalid("derivedFrom.range.start and .end must be nanoseconds as strings")
    if parse_ns(end_raw, "range.end") <= parse_ns(start_raw, "range.start"):
        raise DerivationInvalid("derivedFrom.range.end must be after range.start")
    label = raw.get("label")
    entry_id = raw.get("entry_id")
    if label is not None and (not isinstance(label, str) or not label.strip() or len(label) > 512):
        raise DerivationInvalid("derivedFrom.label must be 1-512 characters")
    if entry_id is not None and (not isinstance(entry_id, str) or not _TOKEN.match(entry_id)):
        raise DerivationInvalid("derivedFrom.entryId must be a URL-safe token of 1-64 characters")
    origin = raw.get("origin_rendition")
    origin_rendition = None
    if origin is not None:
        external_id = origin.get("external_id") if isinstance(origin, Mapping) else None
        if not isinstance(external_id, str) or not _EXTERNAL_ID.match(external_id):
            raise DerivationInvalid(
                "derivedFrom.originRendition.externalId must be 1-256 printable characters"
            )
        origin_rendition = {"external_id": external_id}
    return Derivation(
        source_asset_id=source_asset_id,
        rule_id=rule_id,
        method=method,
        start=start_raw,
        end=end_raw,
        label=label.strip() if isinstance(label, str) else None,
        entry_id=entry_id,
        origin_rendition=origin_rendition,
    )


def default_title(source_title: str | None, derivation: Derivation) -> str:
    """``"{source title} — {label}"``, or the range when the rule gave no label."""
    base = (source_title or "").strip() or derivation.source_asset_id
    return f"{base} — {derivation.label or f'{derivation.start}-{derivation.end}'}"


def derived_ranges(edges: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``[{asset_id, rule_id, start, end}]`` for every ``DERIVED_FROM`` edge INTO a source
    whose metadata is a derivation (ns as ints), oldest start first.

    Edges carrying no derivation (an edit's lineage, say) are not ranges and are skipped.
    """
    out: list[dict[str, Any]] = []
    for edge in edges:
        if edge.get("edge_type") != "DERIVED_FROM":
            continue
        meta = edge.get("metadata") if isinstance(edge.get("metadata"), Mapping) else {}
        start, end = meta.get("start"), meta.get("end")
        if not (isinstance(start, str) and isinstance(end, str)):
            continue
        if not (_NS.match(start) and _NS.match(end)):
            continue
        out.append(
            {
                "asset_id": str(edge.get("source_asset_id") or ""),
                "rule_id": str(meta.get("rule_id") or ""),
                "start": int(start),
                "end": int(end),
            }
        )
    out.sort(key=lambda r: (r["start"], r["asset_id"]))
    return out


__all__ = [
    "DERIVATION_CONFLICT",
    "TOKEN_PATTERN",
    "Derivation",
    "DerivationInvalid",
    "default_title",
    "derivation_from",
    "derived_ranges",
]
