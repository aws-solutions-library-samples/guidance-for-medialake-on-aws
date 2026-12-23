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
    tags.TAG_CHECKSUM: "sha1:da39a3ee5e6b4b0d3255bfef95601890afd80709",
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


def _registered(ctx, tag_overrides=None):
    from api.routes import create_asset

    return create_asset._registered_source_facts(ctx, _req({**COPY_TAGS, **(tag_overrides or {})}))


#: The copying connector's own worker (the one that registers its landing bucket's copies):
#: the authorizer's caller connector id is the connector the tags name.
OWN_WORKER = SimpleNamespace(
    is_service=True, tenant_id="t1", raw_claims={"callerConnectorId": "box-conn"}
)


def test_tags_naming_the_registering_workers_own_connector_count():
    """Allow: the tags name the connector the registering worker belongs to."""
    assert _registered(OWN_WORKER) == IDENTITY


def test_tags_naming_another_connector_count_for_nothing():
    """Deny: a worker of another connector (an S3 connector, say) registering a key whose
    tags name the Box connector records nothing, whatever its path: there is no copier rule."""
    other = SimpleNamespace(
        is_service=True, tenant_id="t1", raw_claims={"callerConnectorId": "s3-conn"}
    )
    assert _registered(other) is None


def test_the_comparison_is_exact_not_a_prefix_or_a_case_fold():
    for caller in ("box-conn-2", "BOX-CONN", "box-con"):
        ctx = SimpleNamespace(
            is_service=True, tenant_id="t1", raw_claims={"callerConnectorId": caller}
        )
        assert _registered(ctx) is None, caller


def test_tags_from_anyone_but_a_connector_worker_count_for_nothing():
    ctx = SimpleNamespace(is_service=True, tenant_id="t1", raw_claims={})
    assert _registered(ctx) is None


def test_a_person_naming_a_connector_in_the_tags_records_nothing():
    """Deny: no authorizer connector id, so even matching tags count for nothing."""
    person = SimpleNamespace(is_service=False, tenant_id="t1", raw_claims={})
    assert _registered(person) is None


def test_the_registration_no_longer_asks_the_connectors_service_anything():
    """The copy-targets lookup and its 503 path are gone: the rule needs no other service."""
    from api.routes import create_asset

    assert not hasattr(create_asset, "connector_roots")
    from infra import connector_roots

    assert not hasattr(connector_roots, "get_copiers")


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


def test_a_location_is_merged_and_a_repeat_changes_nothing():
    report = {"location": {"key": "raw/a.mxf", "version_id": "1", "state": "available"}}
    merged, changed = sf.merge_source_facts(IDENTITY, report, now_iso=NOW)
    assert changed and merged["location"] == report["location"]
    again, changed = sf.merge_source_facts(merged, report, now_iso=NOW)
    assert not changed and again == merged


def test_a_location_without_a_version_keeps_the_stored_one():
    stored = {**IDENTITY, "location": {"key": "k", "version_id": "1", "state": "available"}}
    merged, _ = sf.merge_source_facts(
        stored, {"location": {"key": "k", "state": "deleted"}}, now_iso=NOW
    )
    assert merged["location"] == {"key": "k", "version_id": "1", "state": "deleted"}


def test_a_location_is_not_shown_in_the_facts():
    core = {"source_facts": {**IDENTITY, "location": {"key": "k", "state": "available"}}}
    assert "location" not in sf.wire(core)


def test_a_location_report_without_a_source_root_is_refused_before_any_effect():
    from domain.source_facts_service import SourceRootMissing, apply_source_facts

    repo = MagicMock()
    repo.find_meta_core.return_value = {"status": "active", "source_facts": dict(IDENTITY)}
    with pytest.raises(SourceRootMissing):
        apply_source_facts(
            repo,
            "t1",
            "a1",
            caller_connector_id="box-conn",
            report={"location": {"key": "k", "state": "available"}, "removed_at_source": True},
            raced=RuntimeError,
            source_root=lambda _root_id: None,
        )
    repo.put_source_facts.assert_not_called()
    repo.apply_lifecycle.assert_not_called()
