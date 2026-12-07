"""``mode: reconcile`` (1.14.0, changed in 1.15.0, 1.15.1 and 1.17.3): one whole-asset pass after the item Map.

The item mode runs once per interview and can only see its own item, so it cannot tell
which of the asset's earlier interviews, participants and on-screen appearances the run
no longer produces. On a test deployment a re-run over 33 news assets left, from earlier rounds:
interviews over windows no current interview has (still ``active``, still listed with
their participants), asset -> person appearances over vanished or moved windows, an
earlier run's participant whose speaker is not in the interview any more, and every
on-screen (lower-third) appearance an earlier run wrote. This pass sees every item the
run committed and makes the asset's graph match it:

* **Stale roots.** An asset -> root link (``rootRelationshipType``) written by this node
  whose window is no current item's window is removed with the root's outgoing links
  this node wrote, and the root is archived (``POST /entities/{id}/archive``). A root a
  person linked is left alone.
* **Participants of each current root.** The root's links of
  ``participants.relationshipType`` written by this node are kept when the target is a
  participant this run names, or when their slot (``speakerId``) is a speaker this run
  has in the item but left unnamed and no named participant claims. Every other one is
  removed: the speaker is not in the interview any more. 1.15.0: a link kept for an
  unnamed speaker is removed too when this run names its person as another speaker
  anywhere in the asset, because one voice is one person. 1.15.1: a link kept because
  this run names its person carries this run's ``speakerId`` and ``nameSource``; when
  they differ it is replaced. The item mode counts a link with the same endpoints and
  window as already there, so an earlier run's speaker id stayed on it and the person's
  Voice showed another speaker's turns.
  1.17.3: the same rule the other way round. When the links kept for one unnamed
  speaker across the asset's interviews name more than one person, only the person most
  of them name is kept (none on a tie) and the others are removed (``slot_conflict``),
  the kept person taking the removed one's place on that interview (counted in
  ``participants_rewritten``): an earlier run's wrong label on one interview no longer
  survives beside the right person on the others.
* **Windowed asset -> person links.** The asset's links of that type with an end are
  kept when their window is exactly a current root's window and the person is one of
  that root's kept participants; every other one this node wrote is removed, and a kept
  participant with no asset link over the root's window gets one. So the asset's
  appearance list and each interview's participant list describe the same people.
  1.15.1: a kept asset link whose ``speakerId`` or ``nameSource`` differs from its kept
  participant's is replaced with the participant's values.
* **On-screen appearances.** The asset's links of ``onScreen.relationshipType`` with
  ``evidenceModality`` ``onScreen.modality`` (start only) written by this node are kept
  when this run placed that person on screen at that time, and removed otherwise
  (1.15.1: a kept one whose ``speakerId`` is not the card's speaker is replaced). A
  person this run placed on screen who has no description gets ``onScreen.describeTemplate``.
  1.15.0: each part keeps its own spaces, and a description a pipeline wrote that starts
  with the template's first part is replaced when it differs (the 1.14.0 "cardas" text).

Nothing is removed when the run committed no item that passes ``onlyWhen`` (an
extraction that found nothing is not evidence that everything left), or when an item has
no current root (the Map did not finish what this pass reconciles against). Links a
person made are never removed and a description a person or an agent wrote is never
replaced.
"""

from __future__ import annotations

from typing import Any

#: Two windows are "the same window" when both ends agree to this many seconds: the
#: item mode writes the item's own start and end strings, so a current root's window is
#: exactly its item's, while a re-partitioned earlier window moved by 0.3 s or more.
_SAME_WINDOW = 0.0015

JOURNAL_RECONCILED = "MATERIALIZE_ENTITY_GRAPH_RECONCILED"
JOURNAL_RECONCILE_SKIPPED = "MATERIALIZE_ENTITY_GRAPH_RECONCILE_SKIPPED"
JOURNAL_RECONCILE_REMOVED = "MATERIALIZE_ENTITY_GRAPH_RECONCILE_REMOVED"

_NODE_ID = "materialize-entity-graph"


def _written_here(row: dict[str, Any], pipeline_made: Any) -> bool:
    """A link this node wrote: a pipeline's, and (when recorded) by this node."""
    if not pipeline_made(row):
        return False
    provenance = row.get("provenance") if isinstance(row.get("provenance"), dict) else {}
    writer = provenance.get("writerRun") if isinstance(provenance.get("writerRun"), dict) else {}
    node = writer.get("node") if isinstance(writer.get("node"), dict) else {}
    node_id = str(node.get("id") or "")
    return not node_id or node_id == _NODE_ID


def _same(one: tuple[float, float], other: tuple[float, float]) -> bool:
    return abs(one[0] - other[0]) <= _SAME_WINDOW and abs(one[1] - other[1]) <= _SAME_WINDOW


def _differs(meta: dict[str, Any], want: dict[str, Any]) -> bool:
    """A stored value this run gives differently (1.15.1).

    Only a value both sides have counts: a link written without a speaker id is not an
    earlier run's speaker, and an empty value in this run is not a correction.
    """
    for key, value in want.items():
        stored = str(meta.get(key) or "").strip()
        wanted = str(value or "").strip()
        if stored and wanted and stored != wanted:
            return True
    return False


def _items(value: Any, as_json: Any) -> list[dict[str, Any]]:
    raw = as_json(value)
    if isinstance(raw, str) and "{{" in raw:
        raise ValueError(f"materialize-entity-graph: items {raw[:80]!r} did not resolve")
    if isinstance(raw, dict) and isinstance(raw.get("items"), list):
        raw = raw["items"]
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("materialize-entity-graph: reconcile 'items' must be a list of items")
    return [i for i in raw if isinstance(i, dict)]


def _describe_parts(parts: Any, source: dict[str, Any], render: Any) -> str:
    """Render ``describeTemplate``: a list of parts, each kept only when it resolves.

    The first part names the person; when it does not resolve there is no description.
    """
    if isinstance(parts, str):
        parts = [parts]
    if not isinstance(parts, list) or not parts:
        return ""
    rendered = [_render_part(str(p), source, render) for p in parts]
    if not rendered[0]:
        return ""
    return " ".join("".join(rendered).split())


def _render_part(part: str, source: dict[str, Any], render: Any) -> str:
    """One part with its own leading and trailing spaces (1.15.0).

    The handler's ``_render`` strips what it renders, so 1.14.0 joined " as {role}" as
    "as ..." and wrote "shown on a name cardas ...". The spaces belong to the part; a
    part that does not resolve is dropped with them.
    """
    if "{" not in part:
        return part
    text = render(part, source, {})
    if not text:
        return ""
    lead = part[: len(part) - len(part.lstrip())]
    trail = part[len(part.rstrip()) :]
    return f"{lead}{text}{trail}"


def _describe_prefix(parts: Any, source: dict[str, Any], render: Any) -> str:
    """The rendered first part of ``describeTemplate``: what its every text starts with."""
    if isinstance(parts, str):
        parts = [parts]
    if not isinstance(parts, list) or not parts:
        return ""
    return " ".join(_render_part(str(parts[0]), source, render).split())


def run(h: Any, ctx: Any, inputs: Any, config: dict[str, Any], data: dict[str, Any], log: Any):
    """Reconcile the asset's graph with the items this run committed (see module doc).

    ``h`` is the handler module, whose client and helpers this pass reuses.
    """
    spec = config.get("reconcile") if isinstance(config.get("reconcile"), dict) else {}
    root_spec = config.get("root") if isinstance(config.get("root"), dict) else {}
    root_type = str(root_spec.get("entityTypeId") or "").strip()
    root_rel = str(spec.get("rootRelationshipType") or "").strip()
    asset_id = str(config.get("assetId") or "").strip()
    if not (root_type and root_rel and asset_id):
        raise ValueError(
            "materialize-entity-graph: reconcile needs root.entityTypeId, "
            "reconcile.rootRelationshipType and assetId"
        )
    start_path = str(spec.get("startPath") or "start_time")
    end_path = str(spec.get("endPath") or "end_time")
    part_spec = spec.get("participants") if isinstance(spec.get("participants"), dict) else {}
    screen_spec = spec.get("onScreen") if isinstance(spec.get("onScreen"), dict) else {}

    report: dict[str, Any] = {
        "skipped": False,
        "mode": "reconcile",
        "roots_current": 0,
        "roots_retired": [],
        "participants_removed": 0,
        "participants_rewritten": 0,
        "appearances_removed": 0,
        "appearances_added": 0,
        "appearances_rewritten": 0,
        "on_screen_removed": 0,
        "on_screen_rewritten": 0,
        "described": {"written": [], "kept": [], "failed": []},
        "service_calls": 0,
    }

    def _skip(reason: str, **detail: Any):
        log.info(
            JOURNAL_RECONCILE_SKIPPED, extra={"reason": reason, "asset_id": asset_id, **detail}
        )
        return h.NodeOutput(data={**report, "skipped": True, "skipped_reason": reason, **detail})

    items = [
        i for i in _items(config.get("items"), h._as_json) if h._matches(i, config.get("onlyWhen"))
    ]
    windows: list[tuple[tuple[float, float], dict[str, Any]]] = []
    for item in items:
        start = h._seconds(h._walk(item, start_path))
        end = h._seconds(h._walk(item, end_path))
        if start is None or end is None or end <= start:
            continue
        windows.append(((start, end), item))
    if not windows:
        return _skip("no_items")

    lookup = h._resolve_lookup(config.get("lookupPath"), data)
    client = h._Client(
        ctx,
        page_size=int(config.get("pageSize") or 50),
        produced_by_body=h.produced_by(ctx, inputs, inputs.data or {}),
    )

    def _index(window: tuple[float, float] | None) -> int | None:
        if window is None:
            return None
        for idx, (w, _item) in enumerate(windows):
            if _same(window, w):
                return idx
        return None

    def _remove(source_id: str, row: dict[str, Any], target_id: str, *, is_asset: bool, why: str):
        client.unlink(
            source_id=source_id,
            relationship_id=str(row.get("relationshipId") or ""),
            target_id=target_id,
            is_asset_source=is_asset,
        )
        log.info(
            JOURNAL_RECONCILE_REMOVED,
            extra={
                "relationship_type": row.get("relationshipType"),
                "source_id": source_id,
                "target_id": target_id,
                "removed_relationship_id": row.get("relationshipId"),
                "previous_metadata": row.get("metadata") or row.get("attributes"),
                "reason": why,
                "asset_id": asset_id,
            },
        )

    def _row(entity_id: str, rel: str, relationship_id: str) -> dict[str, Any] | None:
        # Every row looked up here is an asset link: ask for that counterpart only, so a
        # person or organisation linked from every hour is not read whole (1.17.2).
        for row in client.rows_of_type(entity_id, rel, counterpart_id=asset_id):
            if str(row.get("relationshipId") or "") == relationship_id:
                return row
        return None

    # --- 1. current and stale roots -------------------------------------------------
    current: dict[int, str] = {}
    stale: list[tuple[str, dict[str, Any]]] = []
    for link in client.asset_links(asset_id, root_rel):
        entity_id = str(link.get("entityId") or "")
        if not entity_id or str(link.get("entityType") or "") != root_type:
            continue
        idx = _index(h._window(link.get("attributes")))
        if (
            idx is not None
            and idx not in current
            and str(link.get("entityStatus") or "active") == "active"
        ):
            current[idx] = entity_id
            continue
        if str(link.get("entityStatus") or "active") != "active":
            continue
        stale.append((entity_id, link))
    missing = [w[1].get(start_path) for i, w in enumerate(windows) if i not in current]
    if missing:
        # The Map did not leave a root over every committed window: reconciling against
        # a partial picture would remove what the run means to keep.
        return _skip("unmatched_items", unmatched_items=[str(m) for m in missing])
    report["roots_current"] = len(current)

    retire: list[str] = []
    for root_id, link in stale:
        row = _row(root_id, root_rel, str(link.get("relationshipId") or ""))
        if row is None or not _written_here(row, h._pipeline_made):
            continue
        _remove(asset_id, row, root_id, is_asset=True, why="stale_root")
        for out in list(client.rows_all(root_id, direction="outgoing")):
            if str(out.get("sourceId") or "") != root_id:
                continue
            if not _written_here(out, h._pipeline_made):
                continue
            _remove(root_id, out, str(out.get("targetId") or ""), is_asset=False, why="stale_root")
        retire.append(root_id)

    # --- 2. participants of each current root ---------------------------------------
    part_rel = str(part_spec.get("relationshipType") or "").strip()
    slot_field = str(part_spec.get("slotField") or "speakerId")
    slot_path = str(part_spec.get("slotPath") or "speaker_id")
    name_path = str(part_spec.get("namePath") or "name")
    source_path = str(part_spec.get("nameSourcePath") or "name_source")
    part_key = str(part_spec.get("lookupKey") or "").strip()
    #: (person id, window index) -> metadata the asset link carries (None: a person's
    #: own participant, whose appearance is kept but never written here).
    desired: dict[tuple[str, int], dict[str, Any] | None] = {}
    #: window indexes whose participants this pass decided.
    decided: set[int] = set()
    if part_rel and part_key:
        #: 1.15.0: person id -> the slots this run names them under, across the asset. An
        #: earlier link kept only because its speaker is unnamed here must not name a
        #: person this run gives to another speaker: one voice is one person, and that
        #: link is what an earlier run's wrong card made.
        voices: dict[str, set[str]] = {}
        for _w, item in windows:
            for participant in h._as_list(
                h._walk(item, str(part_spec.get("each") or "participants"))
            ):
                if not isinstance(participant, dict):
                    continue
                slot = str(h._walk(participant, slot_path) or "").strip()
                name = str(h._walk(participant, name_path) or "").strip()
                record = h._lookup(lookup, part_key, name) if name and slot else None
                if record is not None and record.get("entity_id"):
                    voices.setdefault(str(record["entity_id"]), set()).add(slot)
        #: idx -> (root, its participant rows, planned, planned_meta, unnamed, claimed).
        plans: dict[int, tuple[str, list[dict[str, Any]], dict, dict, set, set]] = {}
        for idx, root_id in current.items():
            item = windows[idx][1]
            planned: dict[str, str] = {}
            #: 1.15.1: person id -> the link metadata this run gives them here.
            planned_meta: dict[str, dict[str, str]] = {}
            unnamed: set[str] = set()
            unresolved = False
            for participant in h._as_list(
                h._walk(item, str(part_spec.get("each") or "participants"))
            ):
                if not isinstance(participant, dict):
                    continue
                slot = str(h._walk(participant, slot_path) or "").strip()
                name = str(h._walk(participant, name_path) or "").strip()
                if not name:
                    if slot:
                        unnamed.add(slot)
                    continue
                record = h._lookup(lookup, part_key, name)
                if record is None or not record.get("entity_id"):
                    unresolved = True
                    continue
                planned[str(record["entity_id"])] = slot
                source = str(h._walk(participant, source_path) or "").strip()
                planned_meta[str(record["entity_id"])] = {
                    k: v for k, v in ((slot_field, slot), ("nameSource", source)) if v
                }
            if unresolved:
                # A participant this run named but could not resolve may be the person an
                # earlier link names; leave this interview as the Map left it.
                continue
            decided.add(idx)
            claimed = {s for s in planned.values() if s}
            rows = [
                row
                for row in client.rows_of_type(root_id, part_rel, direction="outgoing")
                if str(row.get("sourceId") or "") == root_id
            ]
            plans[idx] = (root_id, rows, planned, planned_meta, unnamed, claimed)

        def _carried(row: dict[str, Any], planned: dict, unnamed: set, claimed: set) -> str:
            """The slot an earlier run's link is kept under because this run left that
            speaker unnamed (1.15.0), or "" when the link is not kept that way."""
            target = str(row.get("targetId") or "")
            meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            slot = str(meta.get(slot_field) or "").strip()
            if target in planned or not _written_here(row, h._pipeline_made):
                return ""
            if (
                slot
                and slot in unnamed
                and slot not in claimed
                and not (voices.get(target, set()) - {slot})
            ):
                return slot
            return ""

        #: 1.17.3: one voice is one person across the asset. slot -> person -> how many
        #: of the asset's interviews carry an earlier run's link to them on that slot.
        #: A slot this run leaves unnamed everywhere kept every earlier person on it, so
        #: an earlier run's wrong label on one interview stayed beside the right person
        #: on the others.
        carried: dict[str, dict[str, int]] = {}
        #: (slot, person) -> the metadata of one of their carried links, in root order.
        carried_meta: dict[tuple[str, str], dict[str, Any]] = {}
        for _idx, (_root_id, rows, planned, _meta, unnamed, claimed) in sorted(plans.items()):
            for row in rows:
                slot = _carried(row, planned, unnamed, claimed)
                if slot:
                    target = str(row.get("targetId") or "")
                    counts = carried.setdefault(slot, {})
                    counts[target] = counts.get(target, 0) + 1
                    meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
                    carried_meta.setdefault((slot, target), dict(meta))
        #: slot -> the one person its carried links may keep ("" when none may).
        carried_keep: dict[str, str] = {}
        for slot, counts in carried.items():
            if len(counts) < 2:
                continue
            ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
            carried_keep[slot] = ranked[0][0] if ranked[0][1] > ranked[1][1] else ""

        for idx, (root_id, rows, planned, planned_meta, unnamed, claimed) in sorted(plans.items()):
            #: slot -> the metadata of an earlier label removed from it here (1.17.3).
            relabel: set[str] = set()
            for row in rows:
                target = str(row.get("targetId") or "")
                meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
                slot = _carried(row, planned, unnamed, claimed)
                keep = target in planned or not _written_here(row, h._pipeline_made) or bool(slot)
                why = "not_in_interview"
                if slot and slot in carried_keep and carried_keep[slot] != target:
                    keep, why = False, "slot_conflict"
                    relabel.add(slot)
                if not keep:
                    _remove(root_id, row, target, is_asset=False, why=why)
                    report["participants_removed"] += 1
                    continue
                if not _written_here(row, h._pipeline_made):
                    # A participant a person added: their appearance is kept, not made.
                    desired.setdefault((target, idx), None)
                    continue
                want = planned_meta.get(target, {})
                if _differs(meta, want):
                    # 1.15.1: the same person over the same window, but this run gives
                    # them another speaker (or name source). The item mode saw the link
                    # as already there, so replace it with this run's values.
                    _remove(root_id, row, target, is_asset=False, why="speaker_changed")
                    meta = {**meta, **want}
                    client.link(
                        source_id=root_id,
                        target_id=target,
                        relationship_type=part_rel,
                        metadata=meta,
                        is_asset_source=False,
                    )
                    report["participants_rewritten"] += 1
                desired[(target, idx)] = {
                    k: meta[k] for k in (slot_field, "nameSource") if meta.get(k) not in (None, "")
                }
            # 1.17.3: an earlier label removed from a slot gives way to the slot's person,
            # with the metadata their other links on that slot carry.
            for slot in sorted(relabel):
                person = carried_keep.get(slot) or ""
                if not person or (person, idx) in desired:
                    continue
                meta = carried_meta.get((slot, person)) or {slot_field: slot}
                client.link(
                    source_id=root_id,
                    target_id=person,
                    relationship_type=part_rel,
                    metadata=meta,
                    is_asset_source=False,
                )
                report["participants_rewritten"] += 1
                desired[(person, idx)] = {
                    k: meta[k] for k in (slot_field, "nameSource") if meta.get(k) not in (None, "")
                }

    # --- 3. the asset's windowed and on-screen appearances --------------------------
    screen_rel = str(screen_spec.get("relationshipType") or "").strip()
    screen_key = str(screen_spec.get("lookupKey") or "").strip()
    modality = str(screen_spec.get("modality") or "image")
    #: (person, start) -> the card's speaker this run placed there (1.15.1).
    planned_screen: dict[tuple[str, float], str] = {}
    describe: dict[str, dict[str, Any]] = {}
    if screen_rel and screen_key:
        for _w, item in windows:
            for card in h._as_list(
                h._walk(item, str(screen_spec.get("each") or "on_screen_speakers"))
            ):
                if not isinstance(card, dict):
                    continue
                name = str(h._walk(card, str(screen_spec.get("namePath") or "name")) or "").strip()
                at = h._seconds(h._walk(card, str(screen_spec.get("timePath") or "time")))
                record = h._lookup(lookup, screen_key, name) if name else None
                if record is None or not record.get("entity_id") or at is None:
                    continue
                person = str(record["entity_id"])
                card_slot = str(h._walk(card, slot_path) or "").strip()
                planned_screen.setdefault((person, round(at, 3)), card_slot)
                describe.setdefault(person, card)

    rels = {r for r in (part_rel, screen_rel) if r}
    present: set[tuple[str, int]] = set()
    #: kept participants whose asset link was replaced (1.15.1), re-added below.
    rewritten: set[tuple[str, int]] = set()
    for rel in sorted(rels):
        for link in client.asset_links(asset_id, rel):
            person = str(link.get("entityId") or "")
            relationship_id = str(link.get("relationshipId") or "")
            if not person or not relationship_id:
                continue
            attributes = link.get("attributes") if isinstance(link.get("attributes"), dict) else {}
            windowed = attributes.get("endTime") not in (None, "")
            if rel == part_rel and windowed:
                idx = _index(h._window(attributes))
                if idx is not None and idx not in decided:
                    continue  # this interview was left as the Map wrote it
                key = (person, idx) if idx is not None else None
                if key is not None and key in desired and key not in present:
                    want = desired[key]
                    row = _row(person, rel, relationship_id) if want else None
                    meta = (
                        row.get("metadata")
                        if row is not None and isinstance(row.get("metadata"), dict)
                        else {}
                    )
                    if (
                        row is None
                        or not _written_here(row, h._pipeline_made)
                        or not _differs(meta, want)
                    ):
                        present.add(key)
                        continue
                    # 1.15.1: the participant's appearance over its window, with an
                    # earlier run's speaker: replaced below with the participant's values.
                    _remove(asset_id, row, person, is_asset=True, why="speaker_changed")
                    rewritten.add(key)
                    continue
                row = _row(person, rel, relationship_id)
                if row is None or not _written_here(row, h._pipeline_made):
                    continue
                if key is not None and key not in desired and idx in decided:
                    why = "not_in_interview"
                elif key is not None:
                    why = "duplicate_window"
                else:
                    why = "no_interview_window"
                _remove(asset_id, row, person, is_asset=True, why=why)
                report["appearances_removed"] += 1
            elif rel == screen_rel and not windowed and screen_key:
                row = _row(person, rel, relationship_id)
                if row is None or not _written_here(row, h._pipeline_made):
                    continue
                meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
                if str(meta.get("evidenceModality") or "") != modality:
                    continue
                at = h._seconds(meta.get("startTime", attributes.get("startTime")))
                if at is not None and (person, round(at, 3)) in planned_screen:
                    card_slot = planned_screen[(person, round(at, 3))]
                    if not _differs(meta, {slot_field: card_slot}):
                        continue
                    # 1.15.1: placed here by this run, but under another speaker's id.
                    _remove(asset_id, row, person, is_asset=True, why="speaker_changed")
                    client.link(
                        source_id=asset_id,
                        target_id=person,
                        relationship_type=rel,
                        metadata={**meta, slot_field: card_slot},
                        is_asset_source=True,
                    )
                    report["on_screen_rewritten"] += 1
                    continue
                _remove(asset_id, row, person, is_asset=True, why="not_on_screen")
                report["on_screen_removed"] += 1

    # A kept participant with no appearance over its interview's window gets one, so the
    # asset's list and the interview's list name the same people.
    for (person, idx), meta in sorted(desired.items()):
        if (person, idx) in present or meta is None:
            continue
        item = windows[idx][1]
        client.link(
            source_id=asset_id,
            target_id=person,
            relationship_type=part_rel,
            metadata={
                **meta,
                "startTime": h._walk(item, start_path),
                "endTime": h._walk(item, end_path),
            },
            is_asset_source=True,
        )
        if (person, idx) in rewritten:
            report["appearances_rewritten"] += 1
        else:
            report["appearances_added"] += 1

    client.flush()

    applier = h._actions.ActionApplier(
        ctx,
        base_url=h._entities_base_url(),
        produced_by_body=None,
        policy_ref=str(config.get("policyRef") or h._DEFAULT_POLICY_REF),
        default_namespace=str(config.get("metadataNamespace") or h._DEFAULT_METADATA_NAMESPACE),
        asset_id=asset_id,
    )
    for root_id in retire:
        try:
            applier.archive_interview(
                {
                    "entityRef": {"entityId": root_id},
                    "reason": "Not produced by the latest run over this asset",
                }
            )
        except h._actions.TransientServiceError as exc:
            raise h.NodeTransientError(f"materialize-entity-graph: {exc}") from exc
        report["roots_retired"].append(root_id)

    template = screen_spec.get("describeTemplate")
    if template:
        for person, card in sorted(describe.items()):
            text = _describe_parts(template, card, h._render)
            if not text:
                continue
            try:
                outcome = applier.describe_entity_if_empty(
                    person,
                    text[: h._actions.PERSON_DESCRIPTION_MAX],
                    replace_prefix=_describe_prefix(template, card, h._render),
                )
            except h._actions.TransientServiceError as exc:
                raise h.NodeTransientError(f"materialize-entity-graph: {exc}") from exc
            except h._actions.ActionFailed as exc:
                report["described"]["failed"].append(
                    {"entityId": person, "status": exc.status, "code": exc.code}
                )
                continue
            report["described"][outcome].append(person)

    report["service_calls"] = client.calls + client.requests + applier.calls
    log.info(
        JOURNAL_RECONCILED,
        extra={
            "asset_id": asset_id,
            "roots_current": report["roots_current"],
            "roots_retired": len(report["roots_retired"]),
            "participants_removed": report["participants_removed"],
            "appearances_removed": report["appearances_removed"],
            "appearances_added": report["appearances_added"],
            "on_screen_removed": report["on_screen_removed"],
            "participants_rewritten": report["participants_rewritten"],
            "appearances_rewritten": report["appearances_rewritten"],
            "on_screen_rewritten": report["on_screen_rewritten"],
            "described": len(report["described"]["written"]),
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )
    return h.NodeOutput(data=report)
