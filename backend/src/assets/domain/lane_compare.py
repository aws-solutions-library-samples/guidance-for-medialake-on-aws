"""Time-aligned comparison of two lane versions — the A/B view of two producers.

``diff_segment_versions`` answers "which rows changed" by segment id, which is right for
two versions of ONE producer (an edit carries the id through). Two producers never share
ids: a Pegasus story and a transcript story over the same minutes are different rows, so
an id diff reports everything removed and everything added. This compares by TIME:

* rows are paired by greatest temporal overlap (intersection over union), greedily, best
  pair first, each row used at most once — a pair needs an IoU of at least
  ``min_iou`` to count as "the same segment";
* for each pair it reports the boundary drift in seconds and, per payload field present
  on both sides, whether the values agree (exact for scalars, set equality for lists,
  normalised case/whitespace for strings);
* unpaired rows on either side are listed as ``only_a`` / ``only_b``.

The two sides may be two versions of one lane (same namespace) or versions of two lanes
(``editorial.stories.pegasus`` vs ``editorial.stories.transcript``) — the caller decides;
nothing here depends on the namespace.

Pure: rows in, report out.
"""

from __future__ import annotations

from typing import Any

__all__ = ["compare_lane_versions"]

#: Payload keys that describe the row rather than its content (the injected time range
#: is compared as drift, not as a field).
_SKIP_FIELDS = frozenset({"label", "confidence", "notes", "timerange", "timeRange"})

#: Scalar string fields at most this long are compared as values (a vocabulary, a name);
#: longer ones (summaries, quotes) are prose and only counted as present on both.
_MAX_VALUE_LEN = 120


def _norm(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.casefold().split())
    if isinstance(value, list):
        return sorted(str(_norm(v)) for v in value)
    return value


def _iou(a: dict, b: dict) -> float:
    a0, a1 = int(a.get("start_ms") or 0), int(a.get("end_ms") or 0)
    b0, b1 = int(b.get("start_ms") or 0), int(b.get("end_ms") or 0)
    inter = max(0, min(a1, b1) - max(a0, b0))
    union = max(a1, b1) - min(a0, b0)
    return inter / union if union > 0 else 0.0


def _row_ref(row: dict) -> dict:
    payload = row.get("payload") or {}
    return {
        "segmentId": row.get("segment_id"),
        "startMs": int(row.get("start_ms") or 0),
        "endMs": int(row.get("end_ms") or 0),
        "label": payload.get("label"),
    }


def compare_lane_versions(
    rows_a: list[dict], rows_b: list[dict], *, min_iou: float = 0.3
) -> dict[str, Any]:
    """The time-aligned report for two sets of lane rows (see module docstring)."""
    candidates = sorted(
        ((_iou(a, b), i, j) for i, a in enumerate(rows_a) for j, b in enumerate(rows_b)),
        reverse=True,
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    pairs: list[tuple[float, int, int]] = []
    for iou, i, j in candidates:
        if iou < min_iou:
            break
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        pairs.append((iou, i, j))
    pairs.sort(key=lambda p: int(rows_a[p[1]].get("start_ms") or 0))

    field_stats: dict[str, dict[str, int]] = {}
    matched: list[dict[str, Any]] = []
    drift_total = 0.0
    for iou, i, j in pairs:
        a, b = rows_a[i], rows_b[j]
        pa, pb = a.get("payload") or {}, b.get("payload") or {}
        start_drift = abs(int(a.get("start_ms") or 0) - int(b.get("start_ms") or 0)) / 1000
        end_drift = abs(int(a.get("end_ms") or 0) - int(b.get("end_ms") or 0)) / 1000
        drift_total += start_drift + end_drift
        fields: dict[str, str] = {}
        for key in sorted((set(pa) | set(pb)) - _SKIP_FIELDS):
            va, vb = pa.get(key), pb.get(key)
            stats = field_stats.setdefault(
                key, {"agree": 0, "differ": 0, "both": 0, "onlyA": 0, "onlyB": 0}
            )
            present_a = va not in (None, "", [])
            present_b = vb not in (None, "", [])
            if present_a and not present_b:
                stats["onlyA"] += 1
                fields[key] = "only_a"
            elif present_b and not present_a:
                stats["onlyB"] += 1
                fields[key] = "only_b"
            elif present_a and present_b:
                prose = (isinstance(va, str) and len(va) > _MAX_VALUE_LEN) or (
                    isinstance(vb, str) and len(vb) > _MAX_VALUE_LEN
                )
                if prose:
                    # Two summaries are never equal and rarely wrong for it: prose is
                    # counted as present on both, NOT as agreement, so a reviewer is
                    # not told two different summaries "agree 100%".
                    stats["both"] += 1
                    fields[key] = "both"
                elif _norm(va) == _norm(vb):
                    stats["agree"] += 1
                    fields[key] = "agree"
                else:
                    stats["differ"] += 1
                    fields[key] = "differ"
        matched.append(
            {
                "a": _row_ref(a),
                "b": _row_ref(b),
                "iou": round(iou, 3),
                "startDriftSeconds": round(start_drift, 3),
                "endDriftSeconds": round(end_drift, 3),
                "fields": fields,
            }
        )

    only_a = [_row_ref(r) for i, r in enumerate(rows_a) if i not in used_a]
    only_b = [_row_ref(r) for j, r in enumerate(rows_b) if j not in used_b]
    return {
        "summary": {
            "rowsA": len(rows_a),
            "rowsB": len(rows_b),
            "matched": len(pairs),
            "onlyA": len(only_a),
            "onlyB": len(only_b),
            "meanIou": round(sum(p[0] for p in pairs) / len(pairs), 3) if pairs else None,
            "meanBoundaryDriftSeconds": (
                round(drift_total / (2 * len(pairs)), 3) if pairs else None
            ),
            "minIou": min_iou,
        },
        "fields": field_stats,
        "matched": matched,
        "onlyA": only_a,
        "onlyB": only_b,
    }
