"""``domain.source_facts``: registration from the copy tags, merging reports, ordering."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from domain import source_facts as sf
from domain.register_request import RegisterAssetRequest
from domain.registration_service import register_new_asset

from shared_utilities import source_copy_tags as tags
from tests.assets.location_helpers import wire_loc

NOW = "2026-05-01T00:00:00Z"
COPY_TAGS = {
    tags.TAG_SOURCE_SYSTEM: "box",
    tags.TAG_CONNECTOR_ID: "box-conn",
    tags.TAG_FILE_ID: "f-1",
    tags.TAG_VERSION_ID: "v-1",
    tags.TAG_SHA1: "da39a3ee5e6b4b0d3255bfef95601890afd80709",
}
IDENTITY = {"system": "box", "connector_id": "box-conn", "file_id": "f-1", "version_id": "v-1"}


def _req(object_tags):
    return RegisterAssetRequest.model_validate(
        {
            "source": "connector",
            "storageLocation": wire_loc("s3://b/f-1/clip.mp4"),
            "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
            "connectorId": "s3-conn",
            "objectTags": object_tags,
        }
    )


def test_registration_records_the_source_identity_from_the_tags():
    repo = MagicMock()
    register_new_asset(
        repo,
        tenant_id="t1",
        req=_req(COPY_TAGS),
        user_id="",
        source_facts=sf.registered_source_facts(COPY_TAGS),
    )
    core = repo.mint_asset_atomic.call_args.kwargs["core"]
    assert core["source_facts"] == IDENTITY
    # The tags stay as the asset's source_tags too.
    assert core["source_tags"] == COPY_TAGS


def test_registration_without_the_tags_records_nothing():
    repo = MagicMock()
    register_new_asset(repo, tenant_id="t1", req=_req({}), user_id="")
    assert "source_facts" not in repo.mint_asset_atomic.call_args.kwargs["core"]
    assert sf.registered_source_facts({tags.TAG_FILE_ID: "f-1"}) is None


def _registered(ctx, *, copiers=None, error=None):
    from unittest.mock import patch

    from api.routes import create_asset

    get = MagicMock(return_value=copiers or {}, side_effect=error)
    with patch.object(create_asset.connector_roots, "get_copiers", get):
        return create_asset._registered_source_facts(ctx, _req(COPY_TAGS)), get


WORKER = SimpleNamespace(
    is_service=True, tenant_id="t1", raw_claims={"callerConnectorId": "s3-conn"}
)


def test_a_workers_tags_count_under_the_named_copiers_path():
    facts, get = _registered(WORKER, copiers={"box-conn": "f-1/"})
    assert facts == IDENTITY
    get.assert_called_once_with("t1", "s3-conn")


def test_tags_from_anyone_but_a_connector_worker_count_for_nothing():
    ctx = SimpleNamespace(is_service=True, tenant_id="t1", raw_claims={})
    facts, get = _registered(ctx, copiers={"box-conn": ""})
    assert facts is None
    get.assert_not_called()


@pytest.mark.parametrize(
    "copiers",
    [{}, {"other-conn": ""}, {"box-conn": "elsewhere/"}],
    ids=["no-copiers", "another-copier", "outside-its-path"],
)
def test_tags_naming_a_connector_that_does_not_copy_to_the_key_count_for_nothing(copiers):
    facts, _get = _registered(WORKER, copiers=copiers)
    assert facts is None


def test_unreadable_copy_targets_refuse_the_registration_for_a_retry():
    from infra.connector_roots import ConnectorsUnavailable

    from shared_utilities.exceptions import DependencyUnavailableError

    with pytest.raises(DependencyUnavailableError):
        _registered(WORKER, error=ConnectorsUnavailable("503"))


def test_a_later_copy_moves_the_version_and_cannot_change_the_connector_or_file():
    moved = sf.merge_registered(IDENTITY, {**IDENTITY, "version_id": "v-2"})
    assert moved["version_id"] == "v-2"
    other_connector = {**IDENTITY, "connector_id": "other", "version_id": "v-9"}
    assert sf.merge_registered(IDENTITY, other_connector) == IDENTITY
    other_file = {**IDENTITY, "file_id": "f-2", "version_id": "v-9"}
    assert sf.merge_registered(IDENTITY, other_file) == IDENTITY


def test_merge_keeps_unsent_fields_and_stamps_removal_once():
    first, changed = sf.merge_source_facts(IDENTITY, {"path": "/a", "owner": "o"}, now_iso=NOW)
    assert changed and first["path"] == "/a" and first["updated_at"] == NOW
    removed, _ = sf.merge_source_facts(first, {"removed_at_source": True}, now_iso=NOW)
    again, changed = sf.merge_source_facts(
        removed, {"removed_at_source": True}, now_iso="2026-06-01T00:00:00Z"
    )
    assert not changed and again["removed_at"] == NOW and again["path"] == "/a"
    restored, _ = sf.merge_source_facts(again, {"removed_at_source": False}, now_iso=NOW)
    assert restored["removed_at_source"] is False and "removed_at" not in restored


def test_older_reports_are_stale_and_equal_ones_are_not():
    stored = {**IDENTITY, "modified_at": "2026-02-01T00:00:00Z"}
    with pytest.raises(sf.SourceFactsStale):
        sf.merge_source_facts(stored, {"modified_at": "2026-01-01T00:00:00Z"}, now_iso=NOW)
    sf.merge_source_facts(stored, {"modified_at": "2026-02-01T00:00:00Z"}, now_iso=NOW)
    # No ordering key on either side: accepted (a removal event carries none).
    sf.merge_source_facts(stored, {"removed_at_source": True}, now_iso=NOW)
    # Offsets compare as instants.
    sf.merge_source_facts(stored, {"modified_at": "2026-02-01T05:00:00+02:00"}, now_iso=NOW)


def test_a_sequence_beats_the_modified_time_when_both_have_one():
    stored = {**IDENTITY, "sequence": 3, "modified_at": "2026-02-01T00:00:00Z"}
    sf.merge_source_facts(
        stored, {"sequence": 4, "modified_at": "2025-01-01T00:00:00Z"}, now_iso=NOW
    )
    with pytest.raises(sf.SourceFactsStale):
        sf.merge_source_facts(
            stored, {"sequence": 2, "modified_at": "2027-01-01T00:00:00Z"}, now_iso=NOW
        )


def test_another_file_is_refused():
    with pytest.raises(sf.SourceFactsIdentityMismatch):
        sf.merge_source_facts(IDENTITY, {"file_id": "f-2"}, now_iso=NOW)


def test_wire_and_search_projection_hide_what_they_should():
    core = {"source_facts": {**IDENTITY, "path": "/a", "removed_at_source": True}}
    shown = sf.wire(core)
    assert shown["connectorId"] == "box-conn" and shown["removedAtSource"] is True
    assert "connectorId" not in sf.search_projection(core)
    assert sf.wire({}) is None and sf.search_projection({"source_facts": {}}) is None
