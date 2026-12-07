"""``refresh_catalog``: what changes in the Model descriptor when an upgrade completes."""

from __future__ import annotations

from models.runtime.state.descriptor import hub_source, refresh_catalog

OLD, NEW = "a" * 40, "b" * 40


def _descriptor(source: dict | None) -> dict:
    return {
        "provider_model_id": "huggingface/org/model#default",
        "catalog": {
            "display_name": "Model",
            "trust": "reviewed",
            "trust_evidence": None,
            "source": source,
            "locations": ["home"],
        },
    }


def _hub() -> dict:
    return hub_source(
        repo="org/model",
        revision=OLD,
        variant="default",
        profile="diffusers-async",
        admin_import=False,
        gated=False,
    )


def test_a_hub_upgrade_moves_the_commit_trust_and_locations() -> None:
    evidence = {"test_set": "text-to-image@1", "passed": True}
    catalog = refresh_catalog(
        _descriptor(_hub()),
        version=NEW,
        trust="tested",
        trust_evidence=evidence,
        locations=["loc-b", "home", "home"],
    )
    assert catalog["source"]["revision"] == NEW
    assert catalog["trust"] == "tested" and catalog["trust_evidence"] == evidence
    assert catalog["locations"] == ["home", "loc-b"]
    assert catalog["display_name"] == "Model"


def test_the_stored_descriptor_is_not_modified() -> None:
    descriptor = _descriptor(_hub())
    refresh_catalog(
        descriptor, version=NEW, trust="tested", trust_evidence=None, locations=["home"]
    )
    assert descriptor["catalog"]["source"]["revision"] == OLD
    assert descriptor["catalog"]["trust"] == "reviewed"


def test_a_package_has_no_source_and_keeps_its_trust_without_a_record() -> None:
    catalog = refresh_catalog(
        _descriptor(None), version="2.0.0", trust=None, trust_evidence={}, locations=["home"]
    )
    assert catalog["source"] is None
    assert catalog["trust"] == "reviewed" and catalog["trust_evidence"] is None
