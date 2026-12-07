"""Run a :class:`~domain.graph_plan.GraphPlan` against the search read planes.

Steps, in order:

1. **Resolve** each named entity set. An exact name or alias match (case-insensitive)
   resolves; several exact matches, or no exact match and several close ones, stop the
   search with ``status: needs_clarification`` and the candidates, because guessing
   which "John Smith" was meant returns confident wrong answers. Nothing found is
   ``status: no_match`` for that set.
   Entities of the same type whose names look like another record of the same one
   ("Whitcombe" and "Garrett Whitcombe", "Jackson Hole" and "Jackson Hole, Wyoming") are listed
   as ``similar``, and joined into the set when the step asks for ``includeSimilar``.
   Merging them silently would join two different Whitcombes; leaving them out silently
   loses every moment recorded under the other name.
2. **Hop** along relationship types (the relationships read plane) to derive new sets,
   remembering the edge each new entity was reached by.
3. **Assets** linked to every set (``withAll``) or any (``withAny``), through the asset
   documents' ``entity_ids`` (direct links plus one hop, as entity filters use).
4. **Segments** where the sets co-occur, through the per-segment evidence written by the
   segment indexer, optionally narrowed to evidence kinds. Like assets, a set also matches
   through one carrier: a moment covering an interview or story that is about, mentions,
   features or has as participant one of the set's entities counts as a mention of it,
   with the carrier as ``via``. A topic is usually only on the interview, never on a
   moment of its own.
5. **Group** what was found by the co-occurring entities of a type: per segment when
   segments were asked for and found, otherwise per asset.

The executor is pure over :class:`GraphGateway`, so its behaviour is tested without
OpenSearch. Every result carries the path that explains it, and ``explain`` has one short
line per step.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from domain.graph_plan import EntityStep, GraphPlan, HopStep, SetSelection

#: Candidates returned when a name is ambiguous.
MAX_CANDIDATES = 5
#: Entities a hop may add to a set.
MAX_HOP_RESULTS = 200
#: Groups returned.
MAX_GROUPS = 20
#: Similar-name candidates read, and reported per entity.
MAX_SIMILAR_READ = 25
MAX_SIMILAR = 5
#: Entity types that carry other entities into the moments they span.
CARRIER_TYPES = ("interview", "story")
#: Relationships from a carrier to what it is about.
CARRIER_RELATIONSHIPS = ("about-topic", "mentions", "features-organization", "has-participant")


class GraphGateway(Protocol):
    def find_entities(
        self, tenant_id: str, name: str, entity_type: str | None, limit: int
    ) -> list[dict[str, Any]]: ...

    def get_entities(self, tenant_id: str, ids: list[str]) -> dict[str, dict[str, Any]]: ...

    def find_similar(
        self, tenant_id: str, name: str, entity_type: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """Entities sharing any word of ``name`` (fuzzily), for the similar-name check."""
        ...

    def related_entities(
        self,
        tenant_id: str,
        ids: list[str],
        relationships: tuple[str, ...],
        direction: str,
        to_type: str | None,
        limit: int,
    ) -> list[dict[str, Any]]: ...

    def assets_with(
        self,
        tenant_id: str,
        sets: list[list[str]],
        require_all: bool,
        limit: int,
        any_of: list[list[str]] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """``any_of``: with ``require_all``, also at least one of these sets."""
        ...

    def segments_with(
        self,
        tenant_id: str,
        sets: list[list[str]],
        require_all: bool,
        limit: int,
        any_of: list[list[str]] | None = None,
    ) -> tuple[list[dict[str, Any]], int]: ...


@dataclass
class _Set:
    alias: str
    ids: list[str]
    #: ``{entity_id: {"from": id, "relationship": type}}`` for entities reached by a hop.
    via: dict[str, dict[str, str]] = field(default_factory=dict)


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.lower())


def _resolve(
    gateway: GraphGateway, tenant_id: str, step: EntityStep
) -> tuple[dict[str, Any], list[str]]:
    """The entry for ``entities[]`` in the response, and the resolved ids."""
    entry: dict[str, Any] = {"as": step.alias}
    if step.ids:
        entry.update({"query": {"ids": list(step.ids)}, "status": "resolved", "match": "id"})
        return entry, list(step.ids)

    entry["query"] = {"name": step.name, **({"type": step.entity_type} if step.entity_type else {})}
    found = gateway.find_entities(tenant_id, step.name or "", step.entity_type, MAX_CANDIDATES * 2)
    wanted = _norm(step.name or "")
    wanted_words = set(_words(wanted))

    def names_of(c: dict[str, Any]) -> list[str]:
        return [_norm(n) for n in [c.get("name", ""), *(c.get("aliases") or [])]]

    exact = [c for c in found if wanted in names_of(c)]
    # Every word the user gave is a whole word of the name ("Okoye" in "Marguerite Okoye"),
    # so a fuzzy neighbour ("Harry Kiss") does not make a surname look ambiguous.
    words = [c for c in found if any(wanted_words <= set(_words(n)) for n in names_of(c))]
    tier, match = (exact, "exact") if exact else (words, "partial") if words else (found, "close")
    candidates = [
        {"id": c["entityId"], "name": c.get("name", ""), "type": c.get("entityTypeId", "")}
        for c in tier[:MAX_CANDIDATES]
    ]
    if len(tier) == 1:
        entry.update({"status": "resolved", "match": match, "entity": candidates[0]})
        ids = [tier[0]["entityId"]]
        similar = _similar(gateway, tenant_id, tier[0])
        if similar:
            entry["similar"] = similar
            if step.include_similar:
                ids += [c["id"] for c in similar]
                entry["included"] = [c["id"] for c in similar]
        return entry, ids
    if not found:
        entry["status"] = "not_found"
        return entry, []
    entry.update({"status": "ambiguous", "candidates": candidates})
    return entry, []


def _edit_distance_at_most_one(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = j = 0
    edited = False
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            i += 1
            j += 1
            continue
        if edited:
            return False
        edited = True
        if len(a) == len(b):
            i += 1
        j += 1
    return True


def _looks_like_same(entity_type: str, a: str, b: str) -> bool:
    """Whether two names of one type plausibly name the same entity.

    People: one name's words are all in the other and they share the surname (the last
    word of the longer), so "Whitcombe" matches "Garrett Whitcombe" but "Edmund" does not match
    "Edmund Calloway". Other types: one name's words begin the other ("New York", "New York
    City"; "Jackson Hole", "Jackson Hole, Wyoming"). Any type: one typo apart in a name of
    at least six letters ("JACKSON HOLD"). Never a different first name ("Gar Whitcombe").
    """
    wa, wb = _words(a), _words(b)
    if not wa or not wb or wa == wb:
        return bool(wa) and wa == wb
    short, long_ = (wa, wb) if len(wa) <= len(wb) else (wb, wa)
    if entity_type == "person":
        if set(short) <= set(long_) and long_[-1] in short:
            return True
    elif long_[: len(short)] == short:
        return True
    na, nb = " ".join(wa), " ".join(wb)
    return min(len(na), len(nb)) >= 6 and _edit_distance_at_most_one(na, nb)


def _similar(
    gateway: GraphGateway, tenant_id: str, resolved: dict[str, Any]
) -> list[dict[str, str]]:
    """Other entities of the resolved one's type that look like records of the same one."""
    entity_type = resolved.get("entityTypeId") or None
    names = [resolved.get("name", ""), *(resolved.get("aliases") or [])]
    found = gateway.find_similar(tenant_id, names[0], entity_type, MAX_SIMILAR_READ)
    out: list[dict[str, str]] = []
    for c in found:
        if c.get("entityId") == resolved.get("entityId"):
            continue
        if entity_type and c.get("entityTypeId") != entity_type:
            continue
        theirs = [c.get("name", ""), *(c.get("aliases") or [])]
        if any(_looks_like_same(entity_type or "", m, t) for m in names for t in theirs if m and t):
            out.append(
                {"id": c["entityId"], "name": c.get("name", ""), "type": c.get("entityTypeId", "")}
            )
        if len(out) == MAX_SIMILAR:
            break
    return out


def _carriers(gateway: GraphGateway, tenant_id: str, ids: list[str]) -> dict[str, str]:
    """``{carrier_id: entity_id}``: interviews and stories about the set's entities."""
    if not ids:
        return {}
    edges = gateway.related_entities(
        tenant_id, ids, CARRIER_RELATIONSHIPS, "in", None, MAX_HOP_RESULTS
    )
    out: dict[str, str] = {}
    for edge in edges:
        other = edge.get("otherId")
        if other and edge.get("otherType") in CARRIER_TYPES and other not in ids:
            out.setdefault(other, edge.get("fromId", ""))
    return out


def _hop(gateway: GraphGateway, tenant_id: str, step: HopStep, source: _Set) -> _Set:
    edges = gateway.related_entities(
        tenant_id,
        source.ids,
        step.relationships,
        step.direction,
        step.to_type,
        MAX_HOP_RESULTS,
    )
    out = _Set(step.alias, [])
    for edge in edges:
        other = edge.get("otherId")
        if not other or other in out.via:
            continue
        out.via[other] = {
            "from": edge.get("fromId", ""),
            "relationship": edge.get("relationshipType", ""),
        }
        out.ids.append(other)
    return out


def _evidence_keys(ids: list[str], kinds: tuple[str, ...]) -> list[str]:
    return [f"{kind}:{eid}" for eid in ids for kind in kinds]


def _via_of(source: str) -> str | None:
    """The entity a segment evidence row was reached through, from its ``source``."""
    if source.startswith("span:"):
        return source.removeprefix("span:") or None
    if source.startswith("speaker:") and "@" in source:
        return source.rsplit("@", 1)[1] or None
    return None


def execute(plan: GraphPlan, tenant_id: str, gateway: GraphGateway) -> dict[str, Any]:
    """Run the plan. See the module docstring for the steps and the response shape."""
    explain: list[str] = []
    entries: list[dict[str, Any]] = []
    sets: dict[str, _Set] = {}

    for step in plan.entities:
        entry, ids = _resolve(gateway, tenant_id, step)
        entries.append(entry)
        sets[step.alias] = _Set(step.alias, ids)

    unresolved = [e for e in entries if e["status"] != "resolved"]
    if unresolved:
        ambiguous = [e for e in unresolved if e["status"] == "ambiguous"]
        status = "needs_clarification" if ambiguous else "no_match"
        for e in unresolved:
            what = e["query"].get("name")
            if e["status"] == "ambiguous":
                names = ", ".join(c["name"] for c in e["candidates"])
                explain.append(f"{what!r} matches several entities: {names}.")
            else:
                explain.append(f"No entity named {what!r}.")
        return _response(status, entries, sets, [], [], [], 0, 0, explain, {}, False, _asked(plan))

    names = {e["entity"]["id"]: e["entity"]["name"] for e in entries if e.get("entity")}
    explain.append(
        "Found "
        + ", ".join(
            f"{e['entity']['name']} ({e['entity']['type']})" if e.get("entity") else e["as"]
            for e in entries
        )
        + "."
    )
    for e in entries:
        if not e.get("similar"):
            continue
        others = ", ".join(c["name"] for c in e["similar"])
        names.update({c["id"]: c["name"] for c in e["similar"]})
        if e.get("included"):
            explain.append(f"{e['entity']['name']}: also searched as {others}.")
        else:
            explain.append(
                f"{e['entity']['name']} may also be recorded as {others};"
                " set includeSimilar on that entity to search them too."
            )

    hop_lines: list[tuple[int, str]] = []
    for hop in plan.hops:
        derived = _hop(gateway, tenant_id, hop, sets[hop.source])
        sets[hop.alias] = derived
        rels = "/".join(hop.relationships) or "any relationship"
        target = f" {hop.to_type}" if hop.to_type else ""
        hop_lines.append((len(explain), hop.alias))
        explain.append(
            f"{hop.alias}: {len(derived.ids)}{target} entit{'y' if len(derived.ids) == 1 else 'ies'}"
            f" via {rels} from {hop.source}"
        )

    def ids_of(selection: SetSelection) -> list[list[str]]:
        return [sets[a].ids for a in selection.aliases]

    truncated = False
    assets: list[dict[str, Any]] = []
    asset_total = 0
    if plan.assets is not None:
        groups_ids = ids_of(plan.assets)
        any_ids = [sets[a].ids for a in plan.assets.also_any if sets[a].ids]
        if (any(not ids for ids in groups_ids) and plan.assets.require_all) or (
            plan.assets.also_any and not any_ids
        ):
            explain.append("Assets: none, because a set is empty.")
        else:
            docs, asset_total = gateway.assets_with(
                tenant_id,
                [ids for ids in groups_ids if ids],
                plan.assets.require_all,
                plan.limit,
                **({"any_of": any_ids} if plan.assets.also_any else {}),
            )
            truncated = truncated or asset_total > len(docs)
            assets = [_asset_row(doc, plan.assets, sets) for doc in docs]
            explain.append(f"Assets linked to {_joined(plan.assets)}: {asset_total}.")

    segments: list[dict[str, Any]] = []
    segment_total = 0
    if plan.segments is not None:
        selection = plan.segments.selection
        groups_ids = ids_of(selection)
        any_present = [a for a in selection.also_any if sets[a].ids]
        if (any(not ids for ids in groups_ids) and selection.require_all) or (
            selection.also_any and not any_present
        ):
            explain.append("Segments: none, because a set is empty.")
        else:
            # A moment covering an interview or story about the entity counts as a mention
            # of it (topics in particular live only on the interview).
            carriers: dict[str, dict[str, str]] = {}
            if "mention" in plan.segments.evidence:
                for alias in selection.every_alias:
                    carriers[alias] = _carriers(gateway, tenant_id, sets[alias].ids)

            def keys_for(aliases) -> list[list[str]]:
                return [
                    _evidence_keys(sets[alias].ids, plan.segments.evidence)
                    + [f"mention:{c}" for c in carriers.get(alias, {})]
                    for alias in aliases
                    if sets[alias].ids
                ]

            docs, segment_total = gateway.segments_with(
                tenant_id,
                keys_for(selection.aliases),
                selection.require_all,
                plan.segments.limit,
                **({"any_of": keys_for(any_present)} if selection.also_any else {}),
            )
            truncated = truncated or segment_total > len(docs)
            segments = [
                _segment_row(doc, selection, plan.segments.evidence, sets, carriers) for doc in docs
            ]
            through = len({c for by in carriers.values() for c in by})
            explain.append(
                f"Segments with {_joined(selection)}: {segment_total}"
                f" in {len({s['assetId'] for s in segments})} asset(s)"
                + (
                    f", counting moments of {through} interview(s) or stories about them."
                    if through
                    else "."
                )
            )

    # Every id a response row names, looked up once for display names and types.
    plan_ids = {eid for s in sets.values() for eid in s.ids}
    wanted = set(plan_ids)
    for row in segments:
        wanted.update(row.pop("_ids"))
        wanted.update(ev["via"]["id"] for ev in row["evidence"] if ev.get("via"))
    for row in assets:
        row["_group_ids"] = sorted(row.pop("_ids"))
        wanted.update(row["_group_ids"])
    for s in sets.values():
        wanted.update(v["from"] for v in s.via.values() if v.get("from"))
    lookup = gateway.get_entities(tenant_id, sorted(wanted)[:1000]) if wanted else {}

    for index, alias in hop_lines:
        reached = [(lookup.get(eid) or {}).get("name", "") for eid in sets[alias].ids]
        reached = [n for n in reached if n]
        shown = ", ".join(reached[:8]) + (
            f" and {len(reached) - 8} more" if len(reached) > 8 else ""
        )
        explain[index] += f": {shown}." if shown else "."

    groups: list[dict[str, Any]] = []
    if plan.group_by_type:
        groups = _group(plan.group_by_type, segments, assets, lookup, plan_ids)
        level = groups[0]["level"] if groups else "segment"
        explain.append(
            f"Grouped by {plan.group_by_type}: "
            + (
                ", ".join(
                    f"{g['entity']['name']} ({g['segmentCount'] if level == 'segment' else g['assetCount']})"
                    for g in groups[:5]
                )
                or "none co-occur"
            )
            + "."
        )

    for row in segments:
        for ev in row["evidence"]:
            ev["name"] = (lookup.get(ev["entityId"]) or {}).get("name") or names.get(
                ev["entityId"], ""
            )
            if ev.get("via"):
                info = lookup.get(ev["via"]["id"]) or {}
                ev["via"].update(
                    {"name": info.get("name", ""), "type": info.get("entityTypeId", "")}
                )
    for row in assets:
        for match in row["matches"]:
            match["name"] = (lookup.get(match["entityId"]) or {}).get("name", "")

    if plan.assets is None and plan.segments is None:
        # Only hops: the answer is the entities they reached.
        status = "ok" if any(sets[h.alias].ids for h in plan.hops) else "no_results"
    else:
        status = "ok" if (assets or segments) else "no_results"
    return _response(
        status,
        entries,
        sets,
        assets,
        segments,
        groups,
        asset_total,
        segment_total,
        explain,
        lookup,
        truncated,
        _asked(plan),
    )


def _joined(selection: SetSelection) -> str:
    """ "all of a, b", "any of a, b", or "all of a and any of b, c"."""
    if not selection.require_all:
        return f"any of {', '.join(selection.aliases)}"
    text = f"all of {', '.join(selection.aliases)}"
    if selection.also_any:
        text += f" and any of {', '.join(selection.also_any)}"
    return text


def _asked(plan: GraphPlan) -> list[str]:
    """What the plan asked for, so a caller can tell "none found" from "not asked"."""
    return [k for k, v in (("assets", plan.assets), ("segments", plan.segments)) if v is not None]


def _asset_row(
    doc: dict[str, Any], selection: SetSelection, sets: dict[str, _Set]
) -> dict[str, Any]:
    entity_ids = set(doc.get("entity_ids") or [])
    direct = set(doc.get("entity_ids_direct") or [])
    matches = []
    for alias in selection.every_alias:
        for eid in sets[alias].ids:
            if eid in entity_ids:
                matches.append(
                    {"as": alias, "entityId": eid, "link": "direct" if eid in direct else "related"}
                )
    return {
        "assetId": doc.get("asset_id", ""),
        "title": doc.get("title") or "",
        "assetType": doc.get("asset_type") or "",
        "thumbnail": doc.get("thumbnail_path"),
        "matches": matches,
        "_ids": entity_ids,
    }


def _segment_row(
    doc: dict[str, Any],
    selection: SetSelection,
    kinds: tuple[str, ...],
    sets: dict[str, _Set],
    carriers: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    alias_of: dict[str, str] = {}
    for alias in selection.every_alias:
        for eid in sets[alias].ids:
            alias_of.setdefault(eid, alias)
    #: carrier id -> (alias, the set entity it is about)
    carried: dict[str, tuple[str, str]] = {}
    for alias, by in (carriers or {}).items():
        for carrier, eid in by.items():
            carried.setdefault(carrier, (alias, eid))
    evidence = []
    seen: set[tuple[str, str, str]] = set()
    rows = doc.get("segment_entity_evidence_detail") or []
    # Direct evidence first, so a carried row never hides the entity's own.
    for row in sorted(rows, key=lambda r: r.get("entityId") not in alias_of):
        eid = row.get("entityId")
        kind = row.get("kind")
        if kind not in kinds:
            continue
        if eid in alias_of:
            alias, entity, via = alias_of[eid], eid, _via_of(str(row.get("source") or ""))
        elif eid in carried and kind == "mention":
            (alias, entity), via = carried[eid], eid
        else:
            continue
        key = (alias, entity, kind)
        if key in seen:
            continue
        seen.add(key)
        evidence.append(
            {
                "as": alias,
                "entityId": entity,
                "kind": kind,
                **({"via": {"id": via}} if via and via != entity else {}),
            }
        )
    return {
        "assetId": doc.get("asset_id", ""),
        "assetTitle": doc.get("asset_title") or "",
        "segmentId": doc.get("segment_id", ""),
        "lane": doc.get("namespace", ""),
        "startMs": doc.get("start_ms"),
        "endMs": doc.get("end_ms"),
        "label": doc.get("label") or "",
        "evidence": evidence,
        "_ids": set(doc.get("segment_entity_ids") or []),
        "_all": list(doc.get("segment_entity_ids") or []),
    }


def _group(
    entity_type: str,
    segments: list[dict[str, Any]],
    assets: list[dict[str, Any]],
    lookup: dict[str, dict[str, Any]],
    plan_ids: set[str],
) -> list[dict[str, Any]]:
    def typed(ids) -> list[str]:
        return [
            eid
            for eid in ids
            if eid not in plan_ids and (lookup.get(eid) or {}).get("entityTypeId") == entity_type
        ]

    buckets: dict[str, dict[str, Any]] = {}
    level = "segment" if segments else "asset"
    if segments:
        for index, row in enumerate(segments):
            for eid in typed(row["_all"]):
                bucket = buckets.setdefault(eid, {"assets": set(), "segments": []})
                bucket["assets"].add(row["assetId"])
                bucket["segments"].append(index)
    else:
        for row in assets:
            for eid in typed(row.get("_group_ids") or []):
                buckets.setdefault(eid, {"assets": set(), "segments": []})["assets"].add(
                    row["assetId"]
                )
    for row in segments:
        row.pop("_all", None)

    groups = [
        {
            "entity": {
                "id": eid,
                "name": (lookup.get(eid) or {}).get("name", ""),
                "type": entity_type,
            },
            "level": level,
            "assetCount": len(b["assets"]),
            "segmentCount": len(b["segments"]),
            "assets": sorted(b["assets"]),
            "segments": b["segments"],
        }
        for eid, b in buckets.items()
    ]
    groups.sort(key=lambda g: (-g["segmentCount"], -g["assetCount"], g["entity"]["name"]))
    return groups[:MAX_GROUPS]


def _response(
    status: str,
    entries: list[dict[str, Any]],
    sets: dict[str, _Set],
    assets: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    groups: list[dict[str, Any]],
    asset_total: int,
    segment_total: int,
    explain: list[str],
    lookup: dict[str, dict[str, Any]],
    truncated: bool,
    asked: list[str],
) -> dict[str, Any]:
    for row in segments:
        row.pop("_all", None)
        row.pop("_ids", None)
    for row in assets:
        row.pop("_ids", None)
        row.pop("_group_ids", None)
    return {
        "status": status,
        "entities": entries,
        "sets": [
            {
                "as": s.alias,
                "size": len(s.ids),
                **(
                    {
                        "reachedBy": [
                            {
                                "entityId": eid,
                                "name": (lookup.get(eid) or {}).get("name", ""),
                                "from": v["from"],
                                "relationship": v["relationship"],
                            }
                            for eid, v in list(s.via.items())[:20]
                        ]
                    }
                    if s.via
                    else {}
                ),
            }
            for s in sets.values()
        ],
        "groups": groups,
        "assets": assets,
        "segments": segments,
        "totals": {"assets": asset_total, "segments": segment_total},
        "explain": explain,
        "truncated": truncated,
        "asked": asked,
    }
