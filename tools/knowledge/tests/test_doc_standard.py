"""doc_standard and domain_pages: the documentation standard's checks and page routing."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doc_standard  # noqa: E402
import domain_pages  # noqa: E402

TOPIC = {"type": "Domain Topic", "sources": [{"resource": "../../../backend/src/x"}]}

OVERVIEW_BODY = "\n".join(
    f"## {title}\n\nText.\n" if title != "Architecture" else
    "## Architecture\n\n```mermaid\nflowchart LR\n    a --> b\n```\n\nThe diagram shows a and b.\n"
    for title in doc_standard.OVERVIEW_SECTIONS
)


def _check(rel, fm, body):
    return doc_standard.check_page(rel, fm, body)


def test_a_complete_overview_passes():
    fm = {"type": "Domain Overview", "sources": [{"resource": "x"}]}
    assert _check("domains/x/overview.md", fm, OVERVIEW_BODY) == []


def test_an_overview_names_each_missing_section():
    fm = {"type": "Domain Overview", "sources": [{"resource": "x"}]}
    body = OVERVIEW_BODY.replace("## Limits\n", "")
    errors = _check("domains/x/overview.md", fm, body)
    assert any("missing sections: Limits" in e for e in errors)


def test_an_overview_needs_its_architecture_flowchart():
    fm = {"type": "Domain Overview", "sources": [{"resource": "x"}]}
    body = OVERVIEW_BODY.replace("flowchart LR", "sequenceDiagram")
    assert any("needs a `flowchart`" in e for e in _check("domains/x/overview.md", fm, body))


def test_topic_sections_keep_their_order():
    body = "## Errors\n\nText.\n\n## Overview\n\nText.\n"
    assert any("out of order" in e for e in _check("domains/x/topic.md", TOPIC, body))


def test_a_lifecycle_needs_a_state_diagram():
    body = "## States and transitions\n\n| a | b |\n"
    assert any("stateDiagram-v2" in e for e in _check("domains/x/topic.md", TOPIC, body))


def test_a_diagram_needs_a_sentence_after_it():
    body = "## Overview\n\n```mermaid\nflowchart LR\n    a --> b\n```\n\n| a | b |\n"
    assert any("followed by a sentence" in e for e in _check("domains/x/topic.md", TOPIC, body))


def test_history_dates_and_internal_ids_are_refused_in_prose():
    body = "## Overview\n\nThe route is now returns x since 2026-11-12, per FR-14 and Story 1.4 (§7.1).\n"
    errors = _check("domains/x/topic.md", TOPIC, body)
    assert any("describes history" in e for e in errors)
    assert any("has a date" in e for e in errors)
    assert sum("internal identifier" in e for e in errors) == 3


def test_product_identifiers_in_code_spans_are_allowed():
    body = "## Errors\n\nRefused with `SCHEMA-017` or `FR-12`; see `2026-11-12`.\n"
    assert _check("domains/x/topic.md", TOPIC, body) == []


def test_generated_regions_are_not_checked():
    body = "## Overview\n\n<!-- generated:api:begin -->\nChanges since 2026-01-01 (FR-1)\n<!-- generated:api:end -->\n"
    assert _check("domains/x/topic.md", TOPIC, body) == []


def test_links_to_records_and_reviews_are_refused_but_the_reviews_domain_is_not():
    refused = "## Related\n\n- [Plan](../../records/plans/p.md)\n- [Review](/reviews/r.md)\n"
    allowed = "## Related\n\n- [Reviews](../reviews/overview.md)\n"
    assert len([e for e in _check("domains/x/topic.md", TOPIC, refused) if "record or review" in e]) == 2
    assert _check("domains/x/topic.md", TOPIC, allowed) == []


def test_attribution_keys_are_refused():
    fm = {**TOPIC, "generated": {"by": "x"}, "verified": [{"by": "x", "at": "y"}]}
    errors = _check("domains/x/topic.md", fm, "## Overview\n\nText.\n")
    assert len([e for e in errors if "is not used" in e]) == 2


def test_pages_outside_the_standard_are_not_checked():
    body = "Changes since 2026-01-01 (FR-1). This is now different."
    assert _check("domains/x/concept.md", {"type": "Domain Service"}, body) == []


def test_routing_prefers_the_standard_layout(tmp_path):
    legacy = tmp_path / "domains" / "legacy"
    standard = tmp_path / "domains" / "standard"
    legacy.mkdir(parents=True)
    standard.mkdir(parents=True)
    (legacy / "concept.md").write_text("x")
    for name in ("overview.md", "api.md", "architecture.md"):
        (standard / name).write_text("x")
    assert domain_pages.page_for(legacy, "api") == legacy / "concept.md"
    assert domain_pages.page_for(standard, "api") == standard / "api.md"
    assert domain_pages.page_for(standard, "event-example") is None
    assert [d for d, _ in domain_pages.domain_pages(tmp_path, "facts")] == ["legacy", "standard"]
