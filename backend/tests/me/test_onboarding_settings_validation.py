"""UpdateSettingsRequest bounds the onboarding v2 maps at the API edge.

The keys of ``tours`` / ``checklists`` / ``offered`` become attributes on the
user's single settings item, so an unbounded or free-form key set could grow
that item toward DynamoDB's 400 KB limit and break settings for the user.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from me.api.models import ONBOARDING_MAX_KEYS, UpdateSettingsRequest  # noqa: E402


def _req(onboarding):
    return UpdateSettingsRequest.model_validate({"onboarding": onboarding})


def test_accepts_a_tour_patch():
    req = _req({"tours": {"basics": {"status": "completed", "version": 2, "stepId": None}}})
    assert req.onboarding["tours"]["basics"]["status"] == "completed"


def test_accepts_checklist_manual_ticks_and_offers():
    _req(
        {
            "checklists": {"tenant-setup": {"manual": {"branding": True}}},
            "offered": {"assets": True},
        }
    )


def test_accepts_sample_data_and_clearing_it():
    _req({"sampleData": {"loadedAt": "x", "assetIds": ["a"], "collectionIds": [], "entityIds": []}})
    _req({"sampleData": None})


@pytest.mark.parametrize("bad_key", ["Basics", "has space", "a.b", "", "x" * 65, "../etc"])
def test_rejects_free_form_ids(bad_key):
    with pytest.raises(ValidationError):
        _req({"tours": {bad_key: {"status": "completed"}}})


def test_rejects_too_many_entries():
    tours = {f"t{i}": {"status": "completed"} for i in range(ONBOARDING_MAX_KEYS + 1)}
    with pytest.raises(ValidationError):
        _req({"tours": tours})


def test_rejects_unknown_tour_status():
    with pytest.raises(ValidationError):
        _req({"tours": {"basics": {"status": "pending-forever"}}})


def test_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        _req({"tours": {"basics": {"status": "completed", "payload": "x" * 1000}}})


def test_rejects_non_boolean_manual_ticks():
    with pytest.raises(ValidationError):
        _req({"checklists": {"tenant-setup": {"manual": {"branding": "yes"}}}})


def test_rejects_malformed_sample_data():
    with pytest.raises(ValidationError):
        _req({"sampleData": {"assetIds": ["a"]}})  # loadedAt is required


# --- strictness: everything accepted is persisted, so everything is bounded ---


def test_rejects_unknown_top_level_keys():
    with pytest.raises(ValidationError):
        _req({"junk": "x" * 300_000})


def test_rejects_an_oversized_resume_step():
    with pytest.raises(ValidationError):
        _req({"tours": {"basics": {"status": "in_progress", "stepId": "s" * 5000}}})


def test_rejects_wrongly_typed_fields():
    with pytest.raises(ValidationError):
        _req({"tours": {"basics": {"status": "completed", "version": "two"}}})
    with pytest.raises(ValidationError):
        _req({"checklists": {"tenant-setup": {"collapsed": "yes"}}})
    with pytest.raises(ValidationError):
        _req({"version": True})


def test_rejects_oversized_timestamps_and_sample_ids():
    with pytest.raises(ValidationError):
        _req({"welcomeSeenAt": "t" * 1000})
    with pytest.raises(ValidationError):
        _req(
            {
                "sampleData": {
                    "loadedAt": "x",
                    "assetIds": ["a" * 500],
                    "collectionIds": [],
                    "entityIds": [],
                }
            }
        )
    with pytest.raises(ValidationError):
        _req({"sampleData": {"loadedAt": "x", "assetIds": [f"a{i}" for i in range(51)]}})


def test_accepts_partial_patches_that_omit_required_fields():
    """A patch names only what changes; the placeholder never reaches storage."""
    req = _req({"tours": {"basics": {"stepId": "go-assets"}}})
    assert req.onboarding == {"tours": {"basics": {"stepId": "go-assets"}}}


@pytest.mark.parametrize("legacy", ["productTour", "systemSetup"])
def test_the_retired_v1_tracks_are_rejected(legacy):
    with pytest.raises(ValidationError):
        _req({legacy: {"status": "completed", "seenVersion": 1, "completedSteps": []}})


def test_prompts_disabled_is_a_boolean_switch():
    assert _req({"promptsDisabled": True}).onboarding == {"promptsDisabled": True}
    with pytest.raises(ValidationError):
        _req({"promptsDisabled": "yes"})
