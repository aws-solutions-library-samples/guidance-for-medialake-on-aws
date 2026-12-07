"""Normalize Partition node handler (1.0.0) — make a claimed partition an actual one.

A model asked to partition a transcript answers with something that *looks* like a
partition and is not. Measured on two real programmes: 4 of 13 and 1 of 17
boundaries were not values any cue carries, and the segments left holes — one hole
of 34 cues swallowed a named person's entire clip together with the presenter's
introduction of him. The JSON was valid, the output contract was satisfied, and
nothing signalled the loss.

This node turns the claim into a fact, deterministically:

1. **Snaps** every boundary to a real cue value. A time that is merely CLOSE to a
   cue is worse than a wrong one, because it looks right.
2. **Orders** the segments by their snapped start, so a list emitted out of order
   does not produce phantom gaps.
3. **Closes** every hole by INSERTING a segment, never by extending a neighbour.
   Extending is a silent claim: growing the previous segment over a hole would
   attribute its content — a different story, a different speaker — to the wrong
   item. Inserting says "this range exists and is untyped", which is true.
4. **Reports** the holes it filled, with their cue ranges, so a repair pass can
   target exactly those and nothing else.

It asserts nothing about *meaning*. It never merges, never re-labels, never
decides that two segments are one — every one of those is a judgement, and
judgements measurably do not survive being asked for in prose. This node only
enforces arithmetic that the caller can check.

It names no domain: the list, the time fields and the cue source are all declared,
the same way ``load-output`` knows ``startField`` and nothing about diarization.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

logger = logging.getLogger(__name__)

JOURNAL_NORMALIZED = "NORMALIZE_PARTITION_NORMALIZED"

_VAR = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts and lists; ``None`` on any missing segment."""
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _as_json(value: Any) -> Any:
    """Parse a JSON string in place, else return the value.

    An LLM node returns the model answer verbatim, and ``load-output`` emits its
    cue list as a JSON string, so both arrive as text nothing could walk into.
    """
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _seconds(value: Any) -> float | None:
    """Parse ``hh:mm:ss(.sss)`` or a bare number into seconds.

    Needed only to snap and to order — never to emit. Emitted boundaries are
    always a cue's own string, copied, so no formatting choice of ours can leak
    into the output.
    """
    if value is None:
        return None
    text = str(value).strip()
    m = re.match(r"^(\d+):(\d{1,2}):(\d{1,2}(?:\.\d+)?)$", text)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    try:
        return float(text)
    except ValueError:
        return None


class _Cues:
    """The cue list, indexed for exact lookup and for nearest-value snapping."""

    def __init__(self, cues: list[dict[str, Any]], start_field: str, end_field: str) -> None:
        self.rows: list[dict[str, Any]] = []
        for _i, c in enumerate(cues):
            if not isinstance(c, dict):
                continue
            s, e = c.get(start_field), c.get(end_field)
            ss, es = _seconds(s), _seconds(e)
            if ss is None or es is None:
                continue
            self.rows.append(
                {
                    "index": len(self.rows),
                    "raw": c,
                    "start": s,
                    "end": e,
                    "s": ss,
                    "e": es,
                }
            )
        if not self.rows:
            raise ValueError(
                "normalize-partition: the cue list resolved to no usable rows "
                f"(startField={start_field!r} endField={end_field!r})"
            )
        self.by_start = {str(r["start"]): r for r in self.rows}
        self.by_end = {str(r["end"]): r for r in self.rows}

    def snap_start(self, value: Any) -> tuple[dict[str, Any], bool]:
        """Return (cue, was_exact) for a claimed segment start."""
        exact = self.by_start.get(str(value))
        if exact:
            return exact, True
        target = _seconds(value)
        if target is None:
            return self.rows[0], False
        return min(self.rows, key=lambda r: abs(r["s"] - target)), False

    def snap_end(self, value: Any) -> tuple[dict[str, Any], bool]:
        exact = self.by_end.get(str(value))
        if exact:
            return exact, True
        target = _seconds(value)
        if target is None:
            return self.rows[-1], False
        return min(self.rows, key=lambda r: abs(r["e"] - target)), False


def _resolve_cues(_ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> Any:
    """Resolve the cue list, from this node's input or from any node's output.

    ``cues`` accepts a ``{{nodes.<alias>.output.<field>}}`` reference because the
    cue list belongs to the node that loaded the transcript, which is not
    necessarily this node's immediate upstream — the middleware's resolver can
    reach any node, so the wiring does not have to be an edge.
    """
    raw = config.get("cues")
    if isinstance(raw, str) and raw.strip():
        if _VAR.search(raw):
            # Already substituted by the middleware when it baked the config; if
            # it survived unresolved, say so rather than silently using nothing.
            raise ValueError(
                f"normalize-partition: 'cues' still contains an unresolved "
                f"reference {raw.strip()[:80]!r}. Nothing validates alias "
                "references at deploy time, so an unresolved one must fail here."
            )
        return _as_json(raw)
    return _as_json(_walk(data, config.get("cuesSourcePath")))


def _find_absorbed(
    items: list[dict[str, Any]],
    cues: _Cues,
    config: dict[str, Any],
    start_field: str,
) -> list[dict[str, Any]]:
    """Report voices that speak inside an item but are not among its participants.

    An item that declares two participants while three distinct voices speak
    inside its span has absorbed something — on real material, a recorded excerpt
    played into a studio two-way. Measured: a guest's entire clip, and the
    presenter naming him one cue earlier, sat inside a segment whose participants
    were the two people conversing, so he never reached the graph. The absorbed
    voice is not recoverable from the segment; it is only visible by comparing the
    span's cues against what the item claims.

    This is a comparison of two sets, which is why it belongs in a node: it is
    checkable, and it is the fourth signal in this work that had to be measured
    rather than asked for.

    Reported ONLY for items that declare at least one participant. An item with
    none — a monologue, a filler — is not absorbing a voice, it simply is not a
    conversation, and flagging every monologue's speaker would bury the real
    finding in noise.

    The node deliberately does NOT split the item. Where the clip begins and ends,
    and whether it deserves to be its own item, is a judgement; reporting that a
    voice is unaccounted for is arithmetic. Splitting on this signal alone would
    also break the partition it just guaranteed.
    """
    speaker_field = str(config.get("speakerField") or "speaker_id")
    participants_path = str(config.get("participantsPath") or "participants")
    p_speaker_field = str(config.get("participantSpeakerField") or speaker_field)

    found: list[dict[str, Any]] = []
    for position, item in enumerate(items):
        participants = _walk(item, participants_path)
        if not isinstance(participants, list) or not participants:
            continue
        declared = {
            str(p.get(p_speaker_field))
            for p in participants
            if isinstance(p, dict) and p.get(p_speaker_field)
        }
        if not declared:
            continue

        # Which voices actually speak in the span, and where.
        heard: dict[str, list[int]] = {}
        for index in range(item["_a"], item["_b"] + 1):
            voice = cues.rows[index]["raw"].get(speaker_field)
            if voice:
                heard.setdefault(str(voice), []).append(index)

        for voice, indexes in sorted(heard.items()):
            if voice in declared:
                continue
            found.append(
                {
                    "item_index": position,
                    "speaker_id": voice,
                    "cue_count": len(indexes),
                    "start_cue": indexes[0],
                    "end_cue": indexes[-1],
                    "declared_speakers": sorted(declared),
                    start_field: cues.rows[indexes[0]]["start"],
                }
            )
    return found


def _segment_items(
    out: list[dict[str, Any]],
    spec: Any,
    start_field: str,
    end_field: str,
) -> list[dict[str, Any]]:
    """Project the normalised items into ``{timeRange, payload}`` write-ready rows.

    Emitted so a timeline lane can be written from the SAME boundaries the entity
    graph is built on. Doing it here rather than in a mapper of its own is the point:
    this node is what snapped those boundaries to real cue values, and a second step
    re-deriving a span from the raw model output would drift from the entity whose
    mint key is built on the snapped start — the lane marker and the interview would
    then disagree about where the interview begins.

    ``rate`` is 1 because the fields are SECONDS, which is the same convention
    ``load-output`` writes for the diarization lane. An OTIO ``RationalTime`` is
    ``{value, rate}``; a bare float in that position is accepted by the loose edge/
    payload path and then means nothing to a consumer that reads the pair.

    Returns ``[]`` when nothing matches — an asset with no interviews is a legitimate
    outcome, and the caller pairs this with ``skipIfEmpty`` on the writing node so an
    empty lane is a recorded no-op rather than a failed run.
    """
    if not isinstance(spec, dict):
        return []

    only = spec.get("onlyWhen")
    keep_path = None
    keep_values: set[str] = set()
    if isinstance(only, dict):
        keep_path = only.get("path")
        keep_values = {str(v) for v in (only.get("equals") or [])}

    label_path = spec.get("labelPath")
    payload_paths = spec.get("payloadPaths") or {}
    # 1.2.0: `payloadPath` copies one object whole (a segment answer's `metadata`, whose
    # keys ARE the lane's field names — no per-field mapping to keep in step), and
    # `skipInserted` leaves out the fillers the node inserted to close holes: right for a
    # SPARSE timeline, where the gaps are the point and a filler is not a finding.
    payload_path = str(spec.get("payloadPath") or "").strip()
    skip_inserted = bool(spec.get("skipInserted", False))

    rows: list[dict[str, Any]] = []
    for item in out:
        if skip_inserted and item.get("_inserted"):
            continue
        if keep_path and keep_values and str(_walk(item, keep_path)) not in keep_values:
            continue
        # Through ``_seconds``, not a float cast: snapping writes back the cue's OWN
        # representation (``a["start"]``), which is a timecode string on a WebVTT-shaped
        # cue list and a number on a numeric one. Reusing the node's own parser keeps one
        # conversion rule — a second one here would disagree the first time a producer
        # changed format, and the failure would be an empty lane with no error.
        start = _seconds(item.get(start_field))
        end = _seconds(item.get(end_field))
        if start is None or end is None:
            continue
        duration = end - start
        if duration < 0:
            # Snapping cannot produce this (an end before its start collapses to the
            # start cue), so it means the caller pointed the fields at the wrong keys.
            continue
        payload: dict[str, Any] = {}
        if payload_path:
            whole = _walk(item, payload_path)
            if isinstance(whole, dict):
                # Empties dropped: a closed vocabulary refuses "", so writing one would
                # fail the whole lane batch.
                payload.update(
                    {k: v for k, v in whole.items() if v is not None and v != "" and v != []}
                )
        if label_path:
            label = _walk(item, label_path)
            if label not in (None, ""):
                payload["label"] = str(label)
        for target, source in payload_paths.items():
            value = _walk(item, source)
            if value not in (None, ""):
                payload[str(target)] = value
        rows.append(
            {
                "timeRange": {
                    "start_time": {"value": start, "rate": 1},
                    "duration": {"value": duration, "rate": 1},
                },
                "payload": payload,
            }
        )
    return rows


def _empty_partition(config: dict[str, Any], cue_count: int) -> dict[str, Any]:
    """The output for an empty (or absent) list under ``allowEmpty``.

    Same keys as a real partition, so a downstream step reads it without a special
    case. No filler covers the timeline: a filler says "something is here that was
    not extracted", and with nothing claimed there is no partition to close.
    """
    payload: dict[str, Any] = {
        "items": [],
        "gaps": [],
        "items_in": 0,
        "items_out": 0,
        "boundaries_snapped": 0,
        "overlaps_trimmed": 0,
        "gaps_filled": 0,
        "gap_cue_count": 0,
        "absorbed_speakers": [],
        "absorbed_count": 0,
        "cue_count": cue_count,
        "coverage": 0.0,
    }
    if config.get("segmentItems") is not None:
        payload["segment_items"] = []
        payload["segment_item_count"] = 0
    list_path = str(config.get("listPath") or "")
    if list_path and "." not in list_path:
        payload[list_path] = []
    return payload


def _unsnapped_partition(
    items: list[Any], config: dict[str, Any], start_field: str, end_field: str
) -> dict[str, Any]:
    """The output for a claimed list with no cues to snap against, under ``allowNoCues``.

    The items are kept as claimed and only ordered by start. Nothing is snapped,
    inserted or trimmed: each of those needs cue boundaries, and inventing them would
    claim a precision the input does not have. ``cue_count`` 0 says so.
    """
    kept = [dict(i) for i in items if isinstance(i, dict)]

    def _start(item: dict[str, Any]) -> float:
        s = _seconds(item.get(start_field))
        return s if s is not None else float("inf")

    kept.sort(key=_start)
    payload: dict[str, Any] = {
        "items": kept,
        "gaps": [],
        "items_in": len(items),
        "items_out": len(kept),
        "boundaries_snapped": 0,
        "overlaps_trimmed": 0,
        "gaps_filled": 0,
        "gap_cue_count": 0,
        "absorbed_speakers": [],
        "absorbed_count": 0,
        "cue_count": 0,
        "coverage": 0.0,
    }
    segment_spec = config.get("segmentItems")
    if segment_spec is not None:
        rows = _segment_items(kept, segment_spec, start_field, end_field)
        payload["segment_items"] = rows
        payload["segment_item_count"] = len(rows)
    list_path = str(config.get("listPath") or "")
    if list_path and "." not in list_path:
        payload[list_path] = kept
    return payload


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Snap, order and close a claimed partition; report every repair."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}

    start_field = str(config.get("startField") or "start_time")
    end_field = str(config.get("endField") or "end_time")
    cue_start = str(config.get("cueStartField") or start_field)
    cue_end = str(config.get("cueEndField") or end_field)

    raw_cues = _resolve_cues(ctx, config, data) or []
    if bool(config.get("allowNoCues")) and isinstance(raw_cues, list) and not raw_cues:
        # 1.4.0: no speech means nothing to snap against. Only an EMPTY list qualifies;
        # rows that cannot be read are still a misconfiguration and fail below.
        cues = None
    else:
        cues = _Cues(raw_cues, cue_start, cue_end)

    root = _as_json(_walk(data, config.get("sourcePath") or None))
    if root is None:
        root = data
    list_path = config.get("listPath") or None
    items = _walk(root, list_path)
    if bool(config.get("allowEmpty")) and (items is None or items == []):
        return NodeOutput(data=_empty_partition(config, len(cues.rows) if cues else 0))
    if not isinstance(items, list) or not items:
        raise ValueError(
            f"normalize-partition: no list at sourcePath={config.get('sourcePath')!r} "
            f"listPath={list_path!r}"
        )
    if cues is None:
        return NodeOutput(data=_unsnapped_partition(items, config, start_field, end_field))

    # --- 1 + 2: snap, then order by the SNAPPED start ----------------------
    snapped: list[dict[str, Any]] = []
    moved = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        a, a_ok = cues.snap_start(item.get(start_field))
        b, b_ok = cues.snap_end(item.get(end_field))
        if not a_ok or not b_ok:
            moved += 1
        if b["index"] < a["index"]:
            # An end before its start is not repairable by snapping; keep the
            # single cue the start landed on rather than inventing a span.
            b = a
        snapped.append(
            {
                **item,
                start_field: a["start"],
                end_field: b["end"],
                "_a": a["index"],
                "_b": b["index"],
            }
        )
    snapped.sort(key=lambda x: (x["_a"], x["_b"]))

    # --- 3: close holes by INSERTING, and trim overlaps -------------------
    template = dict(config.get("fillWith") or {})
    out: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    overlaps = 0
    cursor = 0
    for seg in snapped:
        a, b = seg["_a"], seg["_b"]
        if a > cursor:
            first, last = cues.rows[cursor], cues.rows[a - 1]
            filler = {
                **template,
                start_field: first["start"],
                end_field: last["end"],
                "_a": cursor,
                "_b": a - 1,
                "_inserted": True,
            }
            out.append(filler)
            gaps.append(
                {
                    "start_cue": cursor,
                    "end_cue": a - 1,
                    "cue_count": a - cursor,
                    start_field: first["start"],
                    end_field: last["end"],
                }
            )
        elif a < cursor:
            # Overlap: trim the later segment's start forward. Never move the
            # earlier one's end back — that would shorten a span the model did
            # claim, on the strength of one it claimed later.
            overlaps += 1
            if b < cursor:
                continue  # wholly inside what is already covered
            a = cursor
            seg[start_field] = cues.rows[a]["start"]
            seg["_a"] = a
        out.append(seg)
        cursor = max(cursor, b + 1)

    if cursor <= cues.rows[-1]["index"]:
        first, last = cues.rows[cursor], cues.rows[-1]
        filler = {
            **template,
            start_field: first["start"],
            end_field: last["end"],
            "_a": cursor,
            "_b": last["index"],
            "_inserted": True,
        }
        out.append(filler)
        gaps.append(
            {
                "start_cue": cursor,
                "end_cue": last["index"],
                "cue_count": last["index"] - cursor + 1,
                start_field: first["start"],
                end_field: last["end"],
            }
        )

    inserted = sum(1 for s in out if s.get("_inserted"))
    covered = 0
    for s in out:
        covered += s["_b"] - s["_a"] + 1

    # --- 4: voices present in the span but not declared -------------------
    absorbed = _find_absorbed(out, cues, config, start_field)

    for s in out:
        s.pop("_a", None)
        s.pop("_b", None)

    total = len(cues.rows)
    log.info(
        JOURNAL_NORMALIZED,
        extra={
            "items_in": len(items),
            "items_out": len(out),
            "boundaries_snapped": moved,
            "overlaps_trimmed": overlaps,
            "gaps_filled": inserted,
            "gap_cues": sum(g["cue_count"] for g in gaps),
            "absorbed_speakers": len(absorbed),
            "coverage": round(covered / total, 4) if total else 0.0,
            "cue_count": total,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    payload = {
        "items": out,
        "gaps": gaps,
        "items_in": len(items),
        "items_out": len(out),
        "boundaries_snapped": moved,
        "overlaps_trimmed": overlaps,
        "gaps_filled": inserted,
        "gap_cue_count": sum(g["cue_count"] for g in gaps),
        # Voices heard inside an item but absent from its participants: a clip
        # absorbed into a conversation. Reported, never resolved — where the clip
        # begins and whether it deserves its own item is a judgement.
        "absorbed_speakers": absorbed,
        "absorbed_count": len(absorbed),
        "cue_count": total,
        # Coverage is 1.0 by construction once the holes are inserted. It is
        # reported anyway as a self-check: a value below 1.0 means this node has
        # a bug, not that the model was sloppy.
        "coverage": round(covered / total, 4) if total else 0.0,
    }
    # Write-ready timeline rows, only when asked for. Absent config emits nothing and
    # leaves the payload byte-identical to 1.0.0, which is what makes this a MINOR.
    segment_spec = config.get("segmentItems")
    if segment_spec is not None:
        rows = _segment_items(out, segment_spec, start_field, end_field)
        payload["segment_items"] = rows
        payload["segment_item_count"] = len(rows)
        log.info(
            "normalize-partition: segment rows projected",
            extra={
                "segment_items": len(rows),
                "items_out": len(out),
                "tenant_id": ctx.tenant_id,
                "execution_id": ctx.execution_id,
            },
        )
    # Emit under the caller's own key too, so a downstream step configured
    # against the original list path keeps working unchanged.
    if list_path and "." not in list_path:
        payload[list_path] = out
    return NodeOutput(data=payload)
