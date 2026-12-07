"""A producer lane has exactly its canonical lane's shape.

`editorial.stories.pegasus` and `editorial.stories.transcript` exist so two methods'
output can be compared and the chosen one published to `editorial.stories`. That only
works if all three declare the same fields, requiredness and member vocabularies — a
drift would make a comparison report differences the schema caused, and a copy between
lanes fail validation.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

_SCHEMAS = (
    Path(__file__).resolve().parents[3] / "extensions" / "templates" / "resources" / "schemas"
)
_PAIRS = [
    (base, method)
    for base in ("story-segment-schema", "interview-segment-schema", "news-speaker-segment-schema")
    for method in ("pegasus", "transcript")
] + [("interview-segment-schema", "lowerthirds")]

#: Canonical lanes that ship an OLDER shape than their producer lanes, and the members the
#: producer lanes close with an ``enum`` tightening that the canonical leaves open.
#: Shrink-only: when a canonical adopts the tightenings, its entry fails and must be removed.
CANONICAL_LAGS_LANE: dict[str, frozenset[str]] = {}


def _latest(resource: str) -> dict:
    versions = sorted(
        (p for p in (_SCHEMAS / resource).iterdir() if p.is_dir()),
        key=lambda p: tuple(int(x) for x in p.name.split(".")),
    )
    return json.loads((versions[-1] / "body.json").read_text())


@pytest.mark.parametrize(("base", "method"), _PAIRS, ids=[f"{b}-{m}" for b, m in _PAIRS])
def test_the_producer_lane_declares_the_canonical_fields(base, method):
    canonical, lane = _latest(base), _latest(f"{base}-{method}")
    lagging = CANONICAL_LAGS_LANE.get(base, frozenset())
    differing = {
        c["name"] for c, f in zip(canonical["fields"], lane["fields"], strict=False) if c != f
    }
    assert differing == lagging, (
        f"{base} and its {method} lane differ on {sorted(differing)}; "
        f"expected exactly {sorted(lagging)}"
    )
    # Outside those members the declarations are identical; on them the lane only adds
    # an enum tightening the canonical does not carry.
    untightened = [
        {k: v for k, v in f.items() if k != "tightenings"} if f["name"] in lagging else f
        for f in lane["fields"]
    ]
    assert untightened == canonical["fields"]
    for field in lane["fields"]:
        if field["name"] in lagging:
            assert set(field["tightenings"]) == {"enum"} and field["tightenings"]["enum"]
    assert (lane["scope"], lane["plane"]) == (canonical["scope"], canonical["plane"])
    # <canonical>.<method>: the producer lane sits beside the lane it produces for.
    assert lane["namespace"] == f"{canonical['namespace']}.{method}"
