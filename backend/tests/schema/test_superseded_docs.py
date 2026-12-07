"""The V1 schema design rules must stay documented — carried into OKF.

WHY THIS IS A TEST AND NOT JUST AN EDIT
---------------------------------------
The V1 schema documents (`schema-service-technical-specs.md`, `-architecture.md`,
`-user-stories.md`) described the shipped service in more operational detail than any
V2 artifact, which made them the most likely thing an implementer reached for. They were
removed in the documentation hard-drop; `openwiki/` is now the system of record. What they
held that nothing else states now lives in one section of the schema domain concept, and
this test pins that section so a later edit cannot quietly drop it:

* the list of V1 concepts that are **superseded** — a reader who finds the old model in
  git history must be told, specifically, not to build `(scope, grain, name)` or
  `composes[]`;
* the rules that are **still authoritative** — the OTIO temporal model (start +
  duration, never start + end), the instance metadata-versioning plane (`MetaVersion`),
  the `SCHEMA-NNN` error vocabulary — and tiered storage, recorded with its real status
  (designed, not implemented) so it is neither re-invented blindly nor assumed to exist.

The legacy files must stay deleted: a second, stale copy is exactly what the hard-drop
removed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
CONCEPT = REPO_ROOT / "openwiki" / "domains" / "schema" / "design-rules.md"
SECTION = "## Rules and behaviour"

REMOVED_DOCS = [
    "docs/design/schema-service-technical-specs.md",
    "docs/design/schema-service-architecture.md",
    "docs/design/schema-service-user-stories.md",
]

#: Concepts that must be named as dead, so a reader cannot mistake them for current.
DEAD_CONCEPTS = ["(scope, grain, name)", "composes[]", "observation", "superseded"]

#: Content that must be named as surviving, so a cleanup does not delete real design.
SURVIVING_CONCEPTS = ["OTIO", "MetaVersion", "Tiered storage", "SCHEMA-NNN"]


@pytest.fixture(scope="module")
def section() -> str:
    text = CONCEPT.read_text(encoding="utf-8")
    assert SECTION in text, f"{CONCEPT.relative_to(REPO_ROOT)} has lost {SECTION!r}"
    body = text.split(SECTION, 1)[1]
    # The section ends at the next level-2 heading.
    return body.split("\n## ", 1)[0]


@pytest.mark.parametrize("doc", REMOVED_DOCS)
def test_legacy_document_stays_removed(doc: str) -> None:
    assert not (REPO_ROOT / doc).exists(), (
        f"{doc} is back. Its rules live in the OKF schema concept; a second copy drifts."
    )


@pytest.mark.parametrize("concept", DEAD_CONCEPTS)
def test_section_names_what_is_dead(section: str, concept: str) -> None:
    superseded = section.split("### Still authoritative", 1)[0]
    assert concept in superseded, (
        f"the superseded list must name {concept!r} — a vague 'this is old' note does not "
        "stop someone implementing the specific dead thing"
    )


@pytest.mark.parametrize("concept", SURVIVING_CONCEPTS)
def test_section_names_what_survives(section: str, concept: str) -> None:
    surviving = section.split("### Still authoritative", 1)[1]
    assert concept in surviving, (
        f"the surviving list must name {concept!r}, or a future cleanup deletes content "
        "that has no other home"
    )


def test_temporal_rule_is_stated_exactly(section: str) -> None:
    assert "start + duration, never start + end" in section


def test_tiered_storage_status_is_honest(section: str) -> None:
    """Tiered storage is designed but not built; the section must say which."""
    assert "not implemented" in section and "embedded_service.py" in section


def test_the_v2_contract_carries_the_salvaged_temporal_shapes() -> None:
    """The most load-bearing salvage is in the frozen contract itself."""
    spec = (REPO_ROOT / "docs" / "api" / "schema.yaml").read_text(encoding="utf-8")
    assert "RationalTime" in spec and "TimeRange" in spec and "BoundingBox" in spec
    assert "never start + end" in spec, (
        "the START+DURATION rule must be stated where an implementer will read it — it is the "
        "single most likely thing to get wrong about the temporal model"
    )


def test_segment_writes_enforce_start_plus_duration() -> None:
    """The documented rule is the executed one: segment writes read start_time + duration."""
    src = (REPO_ROOT / "backend" / "src" / "assets" / "domain" / "segment_service.py").read_text(
        encoding="utf-8"
    )
    assert '.get("start_time")' in src and '.get("duration")' in src
    assert '.get("end_time")' not in src
