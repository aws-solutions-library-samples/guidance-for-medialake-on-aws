"""Probe-derived representation facts are deliberately unversioned.

Everything else in the design versions, so the absence needs a stated reason or a reader
assumes it is an omission and either goes looking for the history or adds it. The value
this guards is small and the cost of losing it is a plausible-looking feature nobody
needs: a row per probe per representation, on the highest-cardinality plane, storing
values that are all identical.

The decision is documented on the schema design rules page.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_CONCEPT = Path(__file__).resolve().parents[3] / "openwiki/domains/schema/design-rules.md"
_HEADING = "### Probed representation facts are deliberately unversioned"


@pytest.fixture(scope="module")
def overview() -> str:
    """The section itself: from its heading to the next heading of the same or higher level."""
    text = _CONCEPT.read_text(encoding="utf-8")
    assert _HEADING in text, f"{_CONCEPT.name} has lost {_HEADING!r}"
    body = text.split(_HEADING, 1)[1]
    for stop in ("\n### ", "\n## "):
        body = body.split(stop, 1)[0]
    return _HEADING + body


class TestTheDecisionIsDocumented:
    def test_the_section_exists(self, overview: str) -> None:
        assert overview.startswith(_HEADING)

    def test_it_states_what_position_is(self, overview: str) -> None:
        """The exemption is scoped to the probe-derived Tier 2 facts, named concretely."""
        section = overview
        assert "Tier 2" in section
        assert "probe-derived" in section

    def test_it_says_why_and_not_only_what(self, overview: str) -> None:
        """A bare "this is unversioned" invites someone to fix the omission."""
        section = overview
        assert "regenerable" in section
        assert "which run of MediaInfo" in section

    def test_it_names_the_boundary_so_the_exemption_is_not_over_read(self, overview: str) -> None:
        """Tier 1 IS a selection and the instance plane still applies to AUTHORED values.
        Without the boundary, "probed facts are unversioned" reads as "representations are
        unversioned", which is a different and wrong claim."""
        section = overview
        assert "Tier 1" in section
        assert "authored" in section.lower()
        assert "did a person or a policy decide this, or did a" in section

    def test_it_sits_with_the_other_carried_over_rules(self) -> None:
        """Where a reader of the schema design rules looks for them: inside that section."""
        text = _CONCEPT.read_text(encoding="utf-8")
        rules = text.index("## Rules and behaviour")
        next_section = text.index("\n## ", rules + 1)
        assert rules < text.index(_HEADING) < next_section


class TestNoVersioningExistsForProbedFacts:
    def test_no_probe_version_record_was_built(self) -> None:
        """The guard that makes the doc a decision rather than a description: if someone
        adds a version record for the probe-derived facts, this fails and the doc has
        to be argued with rather than quietly contradicted."""
        source = Path(__file__).resolve().parents[3] / "src"
        offenders = []
        for path in source.rglob("*.py"):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            for needle in (
                "PROBE_VERSION",
                "ProbeVersion",
                "probe_revision",
                "PositionVersion",
            ):
                if needle in text:
                    offenders.append(f"{path.name}: {needle}")
        assert not offenders, "probe-fact versioning appeared: " + ", ".join(offenders)
