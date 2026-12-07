"""The web-verified lower-third stores a name card's organisation under the card's spelling.

On ``sample_evening.mp4`` Karin Dahlin's card read "DOKK SOLUTIONS" and the transcript "Rock
Solutions". merge-onscreen-names writes the card's spelling as ``affiliation`` and keeps the
spoken one as ``affiliation_as_spoken``, and the body's ``organization`` collect spec lists that
field in its ``aliasPaths``. This test runs the collect node and version the body pins, with
the body's own ``organization`` spec, on her participant as the merge writes it, and checks
the one organisation it creates.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.templates import lower_third_chain as chain

#: Karin Dahlin in item 9, as merge-onscreen-names writes her on the sample run (names,
#: role and the affiliation fields only).
KARIN_DAHLIN = {
    "speaker_id": "SPEAKER_11",
    "name": "Karin Dahlin",
    "role": "partner",
    "affiliation": "Dokk Solutions",
    "affiliation_as_spoken": "Dock Solutions",
    "affiliation_source": "lower_third",
    "on_screen_organization": "DOKK SOLUTIONS",
    "name_on_screen_verified": True,
}


def _node(instance_id: str) -> dict[str, Any]:
    return chain.node(chain.body(), instance_id)


@pytest.fixture
def created(monkeypatch) -> list[dict[str, Any]]:
    """The collect node the body pins, with only its ``organization`` spec, against a fake
    Entity Service that starts empty."""
    monkeypatch.setenv("ENTITY_SERVICE_URL", chain.ENTITY_BASE)
    data = {"items": [{"participants": [dict(KARIN_DAHLIN)]}]}
    service = chain.run_collect(chain.body(), data, keys=("organization",), asset_id="asset-1")
    return service.created


def test_the_body_pins_the_card_organisation_chain() -> None:
    assert (_node("n_merge_onscreen")["nodeType"], _node("n_merge_onscreen")["version"]) == (
        "merge-onscreen-names",
        "1.0.0",
    )
    assert _node("n_classify_web")["version"] == "1.0.0"
    assert (_node("n_collect_entities")["nodeType"], _node("n_collect_entities")["version"]) == (
        "resolve-entities",
        "1.0.0",
    )
    [organization] = [
        s
        for s in _node("n_collect_entities")["configuration"]["collect"]
        if s["key"] == "organization"
    ]
    assert organization["namePath"] == "affiliation"
    assert organization["aliasPaths"] == ["affiliation_before_web", "affiliation_as_spoken"]


def test_the_organisation_takes_the_card_spelling_with_the_spoken_one_as_alias(
    created: list[dict[str, Any]],
) -> None:
    assert len(created) == 1, created
    [organization] = created
    assert organization["entityTypeId"] == "organization"
    assert organization["name"] == "Dokk Solutions"
    assert organization["aliases"] == ["Dock Solutions"]


def test_no_entity_is_named_with_the_spoken_spelling(created: list[dict[str, Any]]) -> None:
    assert all(e["name"].casefold() != "dock solutions" for e in created)
