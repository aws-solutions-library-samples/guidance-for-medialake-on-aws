"""Tier 1 anchors on connector-intake provenance.

Two things shipped code got wrong, and both were wrong rather than imprecise:

* Tier 1 anchored on the ``source/original`` **purpose**, and purposes are
  **mutable** — they get promoted (``source/original`` → ``+master/preservation``), there is a
  ``RepresentationPurposesChanged`` event for exactly that, and
  ``assert_reclassify_allowed`` polices which promotions are legal. So the asset's
  technical facts would silently start coming from a different representation the
  first time anyone promoted a rep: a change nobody requested, with no event
  describing it, surfacing as "the asset's format changed on its own".
* It **fell back to the first representation**, which lets a *derived* rep supply
  the asset's facts — the anti-rollup rule broken from the other end. A proxy
  downmixed to 44.1 kHz must not make the asset appear to *have* 44.1 kHz audio.

The anchor is creation provenance: ``produced_by.kind == "connector_run"`` (CD-5),
stamped by ``register_new_asset`` at intake and never touched by
``reclassify_representation``, which is what makes it stable across zero-copy
promotes.
"""

from __future__ import annotations

from domain.original_source import (
    derive_original_source,
    select_tier1_representation,
    tier1_technical,
)
from domain.purposes import SOURCE_ORIGINAL

INTAKE = {
    "representation_id": "rep-intake",
    "purposes": [SOURCE_ORIGINAL],
    "produced_by": {"kind": "connector_run"},
    "technical": {"format": "mov", "sample_rate": 48000},
    "components": [{"format": "mov", "locations": [{"provider": "s3", "connector_id": "conn-1"}]}],
}
PROXY = {
    "representation_id": "rep-proxy",
    "purposes": ["proxy/viewing"],
    "produced_by": {"kind": "node_run"},
    "technical": {"format": "webm", "sample_rate": 44100},
    "components": [{"format": "webm", "locations": [{"provider": "s3"}]}],
}


class TestTheAnchorIsCreationProvenance:
    def test_the_intake_representation_is_selected(self) -> None:
        assert select_tier1_representation([PROXY, INTAKE]) is INTAKE

    def test_selection_does_not_depend_on_order(self) -> None:
        assert select_tier1_representation([INTAKE, PROXY]) is INTAKE

    def test_a_promoted_intake_rep_is_still_the_anchor(self) -> None:
        """The whole reason not to anchor on purpose."""
        promoted = {**INTAKE, "purposes": ["master/preservation"]}
        assert select_tier1_representation([PROXY, promoted]) is promoted

    def test_a_rep_holding_source_original_but_not_intake_is_not_the_anchor(self) -> None:
        """A pipeline-produced rep can hold the purpose; it is still not the source."""
        impostor = {**PROXY, "purposes": [SOURCE_ORIGINAL]}
        assert select_tier1_representation([impostor]) is None


class TestNoDerivedRollup:
    def test_there_is_no_first_representation_fallback(self) -> None:
        assert select_tier1_representation([PROXY]) is None

    def test_an_empty_representation_list_selects_nothing(self) -> None:
        assert select_tier1_representation([]) is None
        assert select_tier1_representation(None) is None  # type: ignore[arg-type]

    def test_a_proxys_facts_never_become_the_assets_facts(self) -> None:
        """44.1 kHz on a proxy must not make the asset appear to have 44.1 kHz audio."""
        assert tier1_technical([PROXY]) == {}

    def test_a_missing_anchor_yields_no_facts_rather_than_a_guess(self) -> None:
        """A filter on a missing field matches nothing, which is the safe outcome."""
        assert tier1_technical([]) == {}


class TestTier1FactsAreWhateverIsKnownNow:
    def test_the_intake_reps_technical_block_is_returned(self) -> None:
        assert tier1_technical([PROXY, INTAKE]) == {"format": "mov", "sample_rate": 48000}

    def test_registration_only_writes_format_and_the_probe_fills_the_rest(self) -> None:
        """Tier 1 is "the source original's facts AS THEY BECOME KNOWN".

        Registration writes only ``format``; the probe supplies the rest later, so
        reading Tier 1 at two moments legitimately returns two different amounts of
        detail. That is also why ``provenance.probe`` is unversioned — it records
        the run, not the content.
        """
        at_registration = {**INTAKE, "technical": {"format": "mov"}}
        assert tier1_technical([at_registration]) == {"format": "mov"}
        after_probe = {**INTAKE, "technical": {"format": "mov", "sample_rate": 48000}}
        assert tier1_technical([after_probe])["sample_rate"] == 48000

    def test_the_returned_facts_are_a_copy(self) -> None:
        """A caller mutating the result must not edit the stored representation."""
        facts = tier1_technical([INTAKE])
        facts["format"] = "tampered"
        assert INTAKE["technical"]["format"] == "mov"

    def test_a_rep_with_no_technical_block_yields_an_empty_dict(self) -> None:
        bare = {"produced_by": {"kind": "connector_run"}}
        assert tier1_technical([bare]) == {}


class TestTheOriginalMarkerStillWorks:
    """``derive_original_source`` shares the CD-5 anchor and must be unaffected."""

    def test_the_intake_rep_yields_a_marker(self) -> None:
        marker = derive_original_source(INTAKE, asset_connector_id="conn-fallback")
        assert marker is not None
        assert marker["connector_id"] == "conn-1"
        assert marker["provider"] == "s3"

    def test_a_derived_rep_yields_no_marker(self) -> None:
        assert derive_original_source(PROXY) is None

    def test_a_promoted_intake_rep_reports_its_promoted_classification(self) -> None:
        """``classifiedAs`` tracks CURRENT purposes while the marker stays put."""
        promoted = {**INTAKE, "purposes": [SOURCE_ORIGINAL, "master/preservation"]}
        marker = derive_original_source(promoted)
        assert marker is not None
        assert marker["classified_as"] == "master/preservation"
