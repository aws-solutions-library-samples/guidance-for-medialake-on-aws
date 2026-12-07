"""The platform judged set is a SOURCE of judgments, not a run.

It carries queries, classes and graded judgments derived from a seeded data model (titles,
entity links, transcript rows). `record_judged_run.py` adds the channel captures that turn it
into a run spec. This pins the shape so the recorder and the harness cannot drift from it.
"""

from __future__ import annotations

import json
from pathlib import Path

from domain.eval_run import JUDGMENT_SCOPES

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "platform_judged_set.json"


def _spec() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_every_query_is_judged_classed_and_scoped():
    spec = _spec()
    assert spec["k"] == 10
    for q in spec["queries"]:
        assert q["query"].strip()
        assert q["queryClass"] in {"identifier", "entity", "free-text"}
        assert q["judgmentScope"] in JUDGMENT_SCOPES
        assert q["judgments"], q["query"]
        assert set(q["judgments"].values()) <= {1, 2, 3}
        assert q["source"]


def test_each_class_has_enough_queries_to_mean_something():
    counts: dict[str, int] = {}
    for q in _spec()["queries"]:
        counts[q["queryClass"]] = counts.get(q["queryClass"], 0) + 1
    assert all(n >= 8 for n in counts.values()), counts


def test_identifier_queries_judge_exactly_their_asset():
    for q in _spec()["queries"]:
        if q["queryClass"] == "identifier":
            assert set(q["judgments"].values()) == {3}


def test_entity_queries_grade_direct_links_above_mentions():
    for q in _spec()["queries"]:
        if q["queryClass"] == "entity":
            assert 3 in q["judgments"].values()
            assert "has-participant (3) / mentions (1)" in q["source"]


def test_queries_are_unique():
    texts = [q["query"] for q in _spec()["queries"]]
    assert len(texts) == len(set(texts))
