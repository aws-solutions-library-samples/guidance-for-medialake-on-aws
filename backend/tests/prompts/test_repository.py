"""Moto-backed tests for the v2 prompts repository.

Covers the single-table layout (metadata / name marker / draft / version), the
three transactional writes, the optimistic draft lock, and the v2 catalog facet
filters that replaced v1's ``model_type``.

The publish transaction gets the most attention: it is the only place where the
catalog facets are denormalized onto the metadata item, and a facet that fails to
denormalize makes the catalog describe a prompt nobody can resolve.

"""

from __future__ import annotations

import pytest
from domain.errors import PromptNameExistsError, PromptSlugExistsError, VersionImmutableError
from domain.models import (
    CapabilityRequirements,
    Draft,
    InputModality,
    ModalityIo,
    OutputContract,
    OutputModality,
    PromptCategory,
    PromptMetadata,
    PromptStatus,
    Segment,
    SegmentRole,
    Slot,
    TemplateVariable,
    Version,
    VersionStatus,
    get_current_timestamp,
)
from infra.repositories import PromptRepository

from shared_utilities.exceptions import ConflictError

TEST_TENANT_ID = "t-test"
TEST_USER_ID = "u-test"
TABLE = "test-prompts-table"


def _repo(ddb, tenant_id: str = TEST_TENANT_ID) -> PromptRepository:
    return PromptRepository(TABLE, tenant_id, dynamodb_resource=ddb)


def _meta(prompt_id: str = "p-1", name: str = "My Prompt", **kw) -> PromptMetadata:
    ts = get_current_timestamp()
    base = {
        "prompt_id": prompt_id,
        "tenant_id": TEST_TENANT_ID,
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "owner": TEST_USER_ID,
        "created_at": ts,
        "created_by": TEST_USER_ID,
        "updated_at": ts,
        "updated_by": TEST_USER_ID,
    }
    base.update(kw)
    return PromptMetadata(**base)


def _draft(prompt_id: str = "p-1", **kw) -> Draft:
    base = {
        "prompt_id": prompt_id,
        "tenant_id": TEST_TENANT_ID,
        "segments": [Segment(segment_id="s1", role=SegmentRole.USER, template_body="Hi {{name}}")],
        "slots": [Slot(name="name")],
        "updated_at": get_current_timestamp(),
        "updated_by": TEST_USER_ID,
    }
    base.update(kw)
    return Draft(**base)


def _version(prompt_id: str = "p-1", version: int = 1, **kw) -> Version:
    ts = get_current_timestamp()
    base = {
        "prompt_id": prompt_id,
        "tenant_id": TEST_TENANT_ID,
        "version": version,
        "release_notes": "initial",
        "segments": [Segment(segment_id="s1", template_body="Hi")],
        "released_at": ts,
        "published_by": TEST_USER_ID,
        "created_at": ts,
        "created_by": TEST_USER_ID,
    }
    base.update(kw)
    return Version(**base)


class TestCreatePrompt:
    def test_writes_metadata_name_marker_and_draft(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())

        assert repo.get_meta("p-1") is not None
        assert repo.get_draft("p-1") is not None
        assert repo.name_exists("My Prompt") is True

    def test_name_marker_is_case_insensitive(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        assert repo.name_exists("my prompt") is True
        assert repo.name_exists("MY PROMPT") is True

    def test_duplicate_name_rejected(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Same Name"), _draft("p-1"))
        with pytest.raises(PromptNameExistsError):
            repo.create_prompt(_meta("p-2", "same name"), _draft("p-2"))

    def test_duplicate_name_leaves_no_partial_write(self, ddb_resource):
        """The whole point of the transaction: a rejected name writes nothing."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Same Name"), _draft("p-1"))
        with pytest.raises(PromptNameExistsError):
            repo.create_prompt(_meta("p-2", "Same Name"), _draft("p-2"))
        assert repo.get_meta("p-2") is None
        assert repo.get_draft("p-2") is None

    def test_another_tenant_may_use_the_same_name(self, ddb_resource):
        _repo(ddb_resource).create_prompt(_meta(), _draft())
        other = _repo(ddb_resource, "t-other")
        other.create_prompt(
            PromptMetadata(prompt_id="p-1", tenant_id="t-other", name="My Prompt"),
            Draft(prompt_id="p-1", tenant_id="t-other"),
        )
        assert other.get_meta("p-1") is not None

    def test_a_prompt_is_not_visible_to_another_tenant(self, ddb_resource):
        _repo(ddb_resource).create_prompt(_meta(), _draft())
        assert _repo(ddb_resource, "t-other").get_meta("p-1") is None


class TestReads:
    def test_missing_items_return_none(self, ddb_resource):
        repo = _repo(ddb_resource)
        assert repo.get_meta("nope") is None
        assert repo.get_draft("nope") is None
        assert repo.get_version("nope", 1) is None

    def test_draft_round_trips_the_full_v2_content(self, ddb_resource):
        repo = _repo(ddb_resource)
        draft = _draft(
            category=PromptCategory.VIDEO_ANALYSIS,
            modality_io=ModalityIo(input=[InputModality.VIDEO], output=[OutputModality.JSON]),
            template_variables=[
                TemplateVariable(name="body", substitute_into="segments[0].template_body")
            ],
            output_contract=OutputContract(json_schema={"type": "object"}),
            metadata={"tuning": {"temperature": 0.25}},
        )
        repo.create_prompt(_meta(), draft)

        loaded = repo.get_draft("p-1")
        assert loaded.category == PromptCategory.VIDEO_ANALYSIS
        assert loaded.modality_io.input == [InputModality.VIDEO]
        assert loaded.template_variables[0].substitute_into == "segments[0].template_body"
        assert loaded.output_contract.json_schema == {"type": "object"}
        assert loaded.slots[0].name == "name"

    def test_floats_survive_the_decimal_round_trip(self, ddb_resource):
        """DynamoDB has no float type, so writes convert; reads must convert back."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft(metadata={"temperature": 0.25}))
        assert float(repo.get_draft("p-1").metadata["temperature"]) == 0.25

    def test_opaque_dict_numbers_hydrate_as_native_types(self, ddb_resource):
        """Numbers inside opaque dicts (json_schema, metadata) must hydrate as
        int/float — not Decimal — or ``model_dump(mode="json")`` serializes
        them as strings, producing invalid JSON Schema on the wire
        (``"maxLength": "500"``)."""
        from decimal import Decimal

        repo = _repo(ddb_resource)
        schema = {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "maxLength": 500},
                "topics": {"type": "array", "minItems": 3, "maxItems": 6},
            },
        }
        repo.create_prompt(
            _meta(),
            _draft(
                output_contract=OutputContract(json_schema=schema),
                metadata={"temperature": 0.25, "max_tokens": 512},
            ),
        )

        loaded = repo.get_draft("p-1")
        props = loaded.output_contract.json_schema["properties"]
        assert props["summary"]["maxLength"] == 500
        assert type(props["summary"]["maxLength"]) is int
        assert type(props["topics"]["minItems"]) is int
        assert type(loaded.metadata["temperature"]) is float
        assert type(loaded.metadata["max_tokens"]) is int
        assert not isinstance(loaded.metadata["temperature"], Decimal)

        # The wire serialization must carry JSON numbers, not strings.
        dumped = loaded.model_dump(mode="json")
        assert dumped["output_contract"]["json_schema"]["properties"]["summary"]["maxLength"] == 500
        assert dumped["metadata"]["temperature"] == 0.25

    def test_structural_keys_are_dropped_on_hydration(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        dumped = repo.get_meta("p-1").model_dump()
        assert "PK" not in dumped
        assert "GSI1PK" not in dumped
        assert "entity_type" not in dumped

    def test_list_versions_is_newest_first(self, ddb_resource):
        repo = _repo(ddb_resource)
        meta = _meta()
        repo.create_prompt(meta, _draft())
        for n in (1, 2, 3):
            meta = repo.get_meta("p-1")
            repo.publish_version(meta, _version(version=n), _draft())
        assert [v.version for v in repo.list_versions("p-1")] == [3, 2, 1]

    def test_count_versions(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        assert repo.count_versions("p-1") == 0
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        assert repo.count_versions("p-1") == 1

    def test_versions_of_one_prompt_do_not_leak_into_another(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "One"), _draft("p-1"))
        repo.create_prompt(_meta("p-2", "Two"), _draft("p-2"))
        repo.publish_version(repo.get_meta("p-1"), _version("p-1", 1), _draft("p-1"))
        assert repo.list_versions("p-2") == []


class TestUpdateMeta:
    def test_partial_update_touches_only_named_fields(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        updated = repo.update_meta("p-1", {"description": "new"}, "u-2")
        assert updated.description == "new"
        assert updated.name == "My Prompt"
        assert updated.updated_by == "u-2"

    def test_null_clears_a_field(self, ddb_resource):
        """Restore relies on writing explicit nulls over the archive markers."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(deleted_at="2026-01-01T00:00:00Z"), _draft())
        updated = repo.update_meta("p-1", {"deleted_at": None}, TEST_USER_ID)
        assert updated.deleted_at is None

    def test_optimistic_lock_rejects_a_stale_write(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            repo.update_meta(
                "p-1",
                {"description": "x"},
                TEST_USER_ID,
                expected_updated_at="1999-01-01T00:00:00Z",
            )

    def test_optimistic_lock_accepts_the_current_value(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        current = repo.get_meta("p-1").updated_at
        updated = repo.update_meta(
            "p-1", {"description": "x"}, TEST_USER_ID, expected_updated_at=current
        )
        assert updated.description == "x"

    def test_updating_a_missing_prompt_fails(self, ddb_resource):
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            _repo(ddb_resource).update_meta("ghost", {"description": "x"}, TEST_USER_ID)

    def test_reserved_word_field_names_are_escaped(self, ddb_resource):
        """``status`` is a DynamoDB reserved word; the repo must alias every name."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        updated = repo.update_meta("p-1", {"status": PromptStatus.ARCHIVED.value}, TEST_USER_ID)
        assert updated.status == PromptStatus.ARCHIVED

    def test_denormalized_facets_can_be_updated(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        updated = repo.update_meta(
            "p-1",
            {
                "category": PromptCategory.VISION.value,
                "modality_io": {"input": ["image"], "output": ["text"]},
                "capability_requirements": {"needs_multimodal": True},
            },
            TEST_USER_ID,
        )
        assert updated.category == PromptCategory.VISION
        assert updated.modality_io.input == [InputModality.IMAGE]
        assert updated.capability_requirements.needs_multimodal is True


class TestRename:
    def test_swaps_the_name_marker(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        renamed = repo.rename(repo.get_meta("p-1"), "Better Name", "u-2")
        assert renamed.name == "Better Name"
        assert renamed.name_revision == 2
        assert repo.name_exists("Better Name") is True
        assert repo.name_exists("My Prompt") is False

    def test_history_rows_are_written_in_the_create_and_rename_transactions(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(slug="my-prompt"), _draft())
        assert repo.get_meta("p-1").name_revision == 1
        repo.rename(repo.get_meta("p-1"), "Better Name", "u-2")
        repo.rename(repo.get_meta("p-1"), "Best Name", "u-3")
        history = repo.list_name_history("p-1")
        assert [(h["revision"], h["name"], h["previousName"], h["reason"]) for h in history] == [
            (1, "My Prompt", None, "created"),
            (2, "Better Name", "My Prompt", "renamed"),
            (3, "Best Name", "Better Name", "renamed"),
        ]
        assert history[0]["changedBy"] == TEST_USER_ID and history[1]["changedBy"] == "u-2"
        assert all(h["coordinate"] == "my-prompt" for h in history)
        assert all(h["resource"] == {"kind": "prompt", "id": "p-1"} for h in history)

    def test_a_past_name_still_finds_the_prompt(self, ddb_resource):
        """The catalog search matches any name the prompt has ever had."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(name="Pegasus News Segments"), _draft())
        repo.rename(repo.get_meta("p-1"), "News Story Segmentation", "u-2")
        assert repo.get_meta("p-1").previous_names == ["Pegasus News Segments"]
        found, _ = repo.list_prompts(
            filters={"q": "pegasus"}, sort="name", page_size=10, cursor=None
        )
        assert [p.prompt_id for p in found] == ["p-1"]
        found, _ = repo.list_prompts(
            filters={"q": "nothing"}, sort="name", page_size=10, cursor=None
        )
        assert found == []

    def test_concurrent_rename_on_a_stale_revision_is_rejected(self, ddb_resource):
        """Two callers read revision 1; the second rename must not record revision 2 twice."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        stale = repo.get_meta("p-1")
        repo.rename(stale, "Better Name", "u-2")
        with pytest.raises(Exception):  # noqa: B017 — the transaction cancels on the counter
            repo.rename(stale, "Another Name", "u-3")
        assert repo.get_meta("p-1").name == "Better Name"
        assert [h["revision"] for h in repo.list_name_history("p-1")] == [1, 2]

    def test_renaming_onto_a_taken_name_is_rejected(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "One"), _draft("p-1"))
        repo.create_prompt(_meta("p-2", "Two"), _draft("p-2"))
        with pytest.raises(PromptNameExistsError):
            repo.rename(repo.get_meta("p-1"), "Two", TEST_USER_ID)

    def test_a_rejected_rename_keeps_the_old_marker(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "One"), _draft("p-1"))
        repo.create_prompt(_meta("p-2", "Two"), _draft("p-2"))
        with pytest.raises(PromptNameExistsError):
            repo.rename(repo.get_meta("p-1"), "Two", TEST_USER_ID)
        assert repo.name_exists("One") is True
        assert repo.get_meta("p-1").name == "One"
        # All-or-nothing: no history row for a rename that did not happen.
        assert [h["revision"] for h in repo.list_name_history("p-1")] == [1]

    def test_frees_the_old_name_for_reuse(self, ddb_resource):
        """``rename`` moves the NAME marker only. The slug marker is a separate
        reference with its own lifecycle (``reslug``), so a second prompt taking
        the freed name must arrive with a slug of its own — the service derives a
        disambiguated one; here the test supplies it."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Original"), _draft("p-1"))
        repo.rename(repo.get_meta("p-1"), "Renamed", TEST_USER_ID)
        repo.create_prompt(_meta("p-2", "Original", slug="original-2"), _draft("p-2"))
        assert repo.get_meta("p-2").name == "Original"
        # And the un-reslugged first prompt still holds the original slug.
        assert repo.get_prompt_id_by_slug("original") == "p-1"


class TestSlugMarkers:
    """The slug is a per-tenant unique reference, held by a ``PROMPTSLUG#`` row."""

    def test_create_claims_the_slug(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Speaker Names", slug="speaker-names"), _draft("p-1"))
        assert repo.slug_exists("speaker-names") is True
        assert repo.get_prompt_id_by_slug("speaker-names") == "p-1"
        assert repo.get_prompt_id_by_slug("nope") is None

    def test_slug_collision_is_reported_as_a_slug_error_not_a_name_error(self, ddb_resource):
        """Two distinct names, one slug: the transaction must blame the right marker."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Foo Bar", slug="foo-bar"), _draft("p-1"))
        with pytest.raises(PromptSlugExistsError):
            repo.create_prompt(_meta("p-2", "Foo-Bar", slug="foo-bar"), _draft("p-2"))
        # Nothing of the failed create landed (the transaction is all-or-nothing).
        assert repo.get_meta("p-2") is None
        assert repo.name_exists("Foo-Bar") is False

    def test_name_collision_is_still_a_name_error(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Same", slug="same"), _draft("p-1"))
        with pytest.raises(PromptNameExistsError):
            repo.create_prompt(_meta("p-2", "same", slug="same-2"), _draft("p-2"))

    def test_reslug_moves_the_marker_and_updates_metadata(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Draft Title", slug="draft-title"), _draft("p-1"))
        repo.reslug("p-1", "draft-title", "final-title", TEST_USER_ID)
        assert repo.get_prompt_id_by_slug("draft-title") is None
        assert repo.get_prompt_id_by_slug("final-title") == "p-1"
        assert repo.get_meta("p-1").slug == "final-title"

    def test_reslug_refuses_a_held_slug(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "One", slug="one"), _draft("p-1"))
        repo.create_prompt(_meta("p-2", "Two", slug="two"), _draft("p-2"))
        with pytest.raises(PromptSlugExistsError):
            repo.reslug("p-2", "two", "one", TEST_USER_ID)
        assert repo.get_meta("p-2").slug == "two"

    def test_claim_slug_is_first_writer_wins(self, ddb_resource):
        """The resolver's self-heal for pre-marker prompts."""
        repo = _repo(ddb_resource)
        assert repo.claim_slug("legacy", "p-old") is True
        assert repo.claim_slug("legacy", "p-other") is False
        assert repo.get_prompt_id_by_slug("legacy") == "p-old"


class TestPutDraft:
    def test_replaces_the_content(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        existing = repo.get_draft("p-1")
        saved = repo.put_draft(
            "p-1",
            _draft(segments=[Segment(segment_id="s9", template_body="new")], slots=[]),
            expected_updated_at=existing.updated_at,
        )
        assert [s.segment_id for s in saved.segments] == ["s9"]
        assert saved.slots == []

    def test_stale_lock_raises_conflict(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        with pytest.raises(ConflictError, match="modified by another request"):
            repo.put_draft("p-1", _draft(), expected_updated_at="1999-01-01T00:00:00Z")

    def test_no_lock_always_writes(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        saved = repo.put_draft("p-1", _draft(metadata={"note": "forced"}), expected_updated_at=None)
        assert saved.metadata["note"] == "forced"

    def test_lock_permits_creating_a_missing_draft(self, ddb_resource):
        """``attribute_not_exists(SK) OR ...`` — a first write must not deadlock."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta("p-1", "Only Meta"), _draft("p-1"))
        ddb_resource.Table(TABLE).delete_item(
            Key={"PK": f"TENANT#{TEST_TENANT_ID}", "SK": "PROMPT#p-1#DRAFT"}
        )
        saved = repo.put_draft("p-1", _draft(), expected_updated_at="1999-01-01T00:00:00Z")
        assert saved is not None

    def test_base_version_is_persisted(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        saved = repo.put_draft("p-1", _draft(base_version=4), expected_updated_at=None)
        assert saved.base_version == 4


class TestPublishVersion:
    def test_freezes_the_version(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())

        stored = repo.get_version("p-1", 1)
        assert stored.version == 1
        assert stored.status == VersionStatus.PUBLISHED
        assert stored.release_notes == "initial"

    def test_denormalizes_the_catalog_facets(self, ddb_resource):
        """The catalog must describe the *published* prompt, not the draft."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        version = _version(
            version=1,
            category=PromptCategory.VIDEO_ANALYSIS,
            modality_io=ModalityIo(
                input=[InputModality.VIDEO], output=[OutputModality.TIMECODED_SEGMENTS]
            ),
            capability_requirements=CapabilityRequirements(
                needs_multimodal=True, needs_time_based_segmentation=True
            ),
        )
        repo.publish_version(repo.get_meta("p-1"), version, _draft())

        meta = repo.get_meta("p-1")
        assert meta.category == PromptCategory.VIDEO_ANALYSIS
        assert meta.modality_io.input == [InputModality.VIDEO]
        assert meta.modality_io.output == [OutputModality.TIMECODED_SEGMENTS]
        assert meta.capability_requirements.needs_time_based_segmentation is True

    def test_activates_the_prompt_and_moves_latest(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())

        meta = repo.get_meta("p-1")
        assert meta.status == PromptStatus.ACTIVE
        assert meta.latest_published_version == 1
        assert meta.aliases["latest"] == 1

    def test_second_publish_moves_latest_only(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        repo.set_alias("p-1", "production", 1, TEST_USER_ID)
        repo.publish_version(repo.get_meta("p-1"), _version(version=2), _draft())

        meta = repo.get_meta("p-1")
        assert meta.aliases == {"latest": 2, "production": 1}
        assert repo.get_version("p-1", 1) is not None

    def test_republishing_the_same_number_is_rejected(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        with pytest.raises(VersionImmutableError):
            repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())

    def test_a_rejected_publish_does_not_move_latest(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=2), _draft())
        with pytest.raises(VersionImmutableError):
            repo.publish_version(repo.get_meta("p-1"), _version(version=2), _draft())
        assert repo.get_meta("p-1").latest_published_version == 2

    def test_rebases_the_draft(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft(base_version=1))
        assert repo.get_draft("p-1").base_version == 1

    def test_output_contract_survives_the_freeze(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        contract = OutputContract(
            json_schema={"type": "object", "properties": {"a": {"type": "number"}}},
            pass_count=3,
        )
        repo.publish_version(
            repo.get_meta("p-1"), _version(version=1, output_contract=contract), _draft()
        )
        stored = repo.get_version("p-1", 1)
        assert stored.output_contract.pass_count == 3
        assert stored.output_contract.json_schema["properties"]["a"]["type"] == "number"


class TestDeprecateVersion:
    def test_marks_the_version_deprecated(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        result = repo.deprecate_version("p-1", 1, "use v2")
        assert result.status == VersionStatus.DEPRECATED
        assert result.deprecation_message == "use v2"

    def test_deprecating_a_missing_version_fails(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        with pytest.raises(Exception, match="ConditionalCheckFailed"):
            repo.deprecate_version("p-1", 9, "gone")


class TestAliases:
    def test_set_and_overwrite(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=2), _draft())

        assert repo.set_alias("p-1", "production", 1, TEST_USER_ID).aliases["production"] == 1
        assert repo.set_alias("p-1", "production", 2, TEST_USER_ID).aliases["production"] == 2

    def test_delete(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        repo.set_alias("p-1", "canary", 1, TEST_USER_ID)
        assert "canary" not in repo.delete_alias("p-1", "canary", TEST_USER_ID).aliases

    def test_delete_leaves_latest_alone(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        repo.set_alias("p-1", "canary", 1, TEST_USER_ID)
        assert repo.delete_alias("p-1", "canary", TEST_USER_ID).aliases == {"latest": 1}

    def test_alias_write_bumps_the_audit_fields(self, ddb_resource):
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        assert repo.set_alias("p-1", "canary", 1, "u-alias").updated_by == "u-alias"


class TestListPrompts:
    def _seed(self, repo, specs):
        for spec in specs:
            repo.create_prompt(_meta(**spec), _draft(spec["prompt_id"]))

    def test_lists_metadata_only(self, ddb_resource):
        """Drafts and versions share the partition but must not appear in the list."""
        repo = _repo(ddb_resource)
        repo.create_prompt(_meta(), _draft())
        repo.publish_version(repo.get_meta("p-1"), _version(version=1), _draft())
        page, cursor = repo.list_prompts()
        assert [p.prompt_id for p in page] == ["p-1"]
        assert cursor is None

    def test_empty_tenant(self, ddb_resource):
        assert _repo(ddb_resource).list_prompts() == ([], None)

    def test_archived_hidden_by_default(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Live"},
                {"prompt_id": "p-2", "name": "Gone", "status": PromptStatus.ARCHIVED},
            ],
        )
        page, _ = repo.list_prompts()
        assert [p.prompt_id for p in page] == ["p-1"]

    def test_include_archived(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Live"},
                {"prompt_id": "p-2", "name": "Gone", "status": PromptStatus.ARCHIVED},
            ],
        )
        page, _ = repo.list_prompts(filters={"include_archived": True})
        assert len(page) == 2

    def test_status_filter(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "A", "status": PromptStatus.DRAFT},
                {"prompt_id": "p-2", "name": "B", "status": PromptStatus.ACTIVE},
            ],
        )
        page, _ = repo.list_prompts(filters={"status": "active"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_status_filter_can_select_archived(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "A"},
                {"prompt_id": "p-2", "name": "B", "status": PromptStatus.ARCHIVED},
            ],
        )
        page, _ = repo.list_prompts(filters={"status": "archived"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_category_filter(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "A", "category": PromptCategory.CHAT},
                {"prompt_id": "p-2", "name": "B", "category": PromptCategory.VIDEO_ANALYSIS},
            ],
        )
        page, _ = repo.list_prompts(filters={"category": "video_analysis"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_owner_filter(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "A", "owner": "u-me"},
                {"prompt_id": "p-2", "name": "B", "owner": "u-them"},
            ],
        )
        page, _ = repo.list_prompts(filters={"owner": "u-me"})
        assert [p.prompt_id for p in page] == ["p-1"]

    def test_input_modality_filter(self, ddb_resource):
        """The v2 replacement for v1's provider-shaped ``model_type``."""
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {
                    "prompt_id": "p-1",
                    "name": "Text",
                    "modality_io": ModalityIo(input=[InputModality.TEXT]),
                },
                {
                    "prompt_id": "p-2",
                    "name": "Video",
                    "modality_io": ModalityIo(input=[InputModality.VIDEO, InputModality.TEXT]),
                },
            ],
        )
        page, _ = repo.list_prompts(filters={"input_modality": "video"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_output_modality_filter(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {
                    "prompt_id": "p-1",
                    "name": "Text",
                    "modality_io": ModalityIo(output=[OutputModality.TEXT]),
                },
                {
                    "prompt_id": "p-2",
                    "name": "Timecoded",
                    "modality_io": ModalityIo(output=[OutputModality.TIMECODED_SEGMENTS]),
                },
            ],
        )
        page, _ = repo.list_prompts(filters={"output_modality": "timecoded_segments"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_capability_filter(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Plain"},
                {
                    "prompt_id": "p-2",
                    "name": "Tools",
                    "capability_requirements": CapabilityRequirements(needs_tool_use=True),
                },
            ],
        )
        page, _ = repo.list_prompts(filters={"capability": "needs_tool_use"})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_unknown_capability_matches_nothing(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(repo, [{"prompt_id": "p-1", "name": "A"}])
        page, _ = repo.list_prompts(filters={"capability": "needs_telepathy"})
        assert page == []

    def test_tag_filter_requires_every_tag(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "A", "tags": ["ads"]},
                {"prompt_id": "p-2", "name": "B", "tags": ["ads", "beta"]},
            ],
        )
        page, _ = repo.list_prompts(filters={"tags": ["ads", "beta"]})
        assert [p.prompt_id for p in page] == ["p-2"]

    def test_text_search_is_case_insensitive(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Video Summarizer"},
                {"prompt_id": "p-2", "name": "Chat Helper"},
            ],
        )
        page, _ = repo.list_prompts(filters={"q": "SUMMAR"})
        assert [p.prompt_id for p in page] == ["p-1"]

    def test_filters_combine(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {
                    "prompt_id": "p-1",
                    "name": "Video One",
                    "category": PromptCategory.VIDEO_ANALYSIS,
                },
                {"prompt_id": "p-2", "name": "Video Two", "category": PromptCategory.CHAT},
            ],
        )
        page, _ = repo.list_prompts(filters={"q": "video", "category": "video_analysis"})
        assert [p.prompt_id for p in page] == ["p-1"]

    def test_sort_by_name(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "zebra"},
                {"prompt_id": "p-2", "name": "Apple"},
            ],
        )
        page, _ = repo.list_prompts(sort="name")
        assert [p.prompt_id for p in page] == ["p-2", "p-1"]

    def test_sort_by_created_at_descending(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Old", "created_at": "2026-01-01T00:00:00Z"},
                {"prompt_id": "p-2", "name": "New", "created_at": "2026-06-01T00:00:00Z"},
            ],
        )
        page, _ = repo.list_prompts(sort="createdAt")
        assert [p.prompt_id for p in page] == ["p-2", "p-1"]

    def test_default_sort_is_updated_at_descending(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Stale", "updated_at": "2026-01-01T00:00:00Z"},
                {"prompt_id": "p-2", "name": "Fresh", "updated_at": "2026-06-01T00:00:00Z"},
            ],
        )
        page, _ = repo.list_prompts()
        assert [p.prompt_id for p in page] == ["p-2", "p-1"]

    def test_pagination_walks_every_item_once(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(repo, [{"prompt_id": f"p-{n}", "name": f"P{n:02d}"} for n in range(5)])

        seen: list[str] = []
        cursor = None
        while True:
            page, cursor = repo.list_prompts(sort="name", page_size=2, cursor=cursor)
            seen.extend(p.prompt_id for p in page)
            if cursor is None:
                break
        assert seen == [f"p-{n}" for n in range(5)]

    def test_final_page_has_no_cursor(self, ddb_resource):
        repo = _repo(ddb_resource)
        self._seed(repo, [{"prompt_id": f"p-{n}", "name": f"P{n}"} for n in range(4)])
        _, cursor = repo.list_prompts(page_size=4)
        assert cursor is None

    def test_cursor_respects_the_filter(self, ddb_resource):
        """The cursor is an offset into the *filtered* set, not the raw partition."""
        repo = _repo(ddb_resource)
        self._seed(
            repo,
            [
                {"prompt_id": "p-1", "name": "Keep A", "tags": ["x"]},
                {"prompt_id": "p-2", "name": "Drop", "tags": []},
                {"prompt_id": "p-3", "name": "Keep B", "tags": ["x"]},
            ],
        )
        page, cursor = repo.list_prompts(filters={"tags": ["x"]}, sort="name", page_size=1)
        assert [p.prompt_id for p in page] == ["p-1"]
        page, cursor = repo.list_prompts(
            filters={"tags": ["x"]}, sort="name", page_size=1, cursor=cursor
        )
        assert [p.prompt_id for p in page] == ["p-3"]
        assert cursor is None

    def test_list_is_tenant_scoped(self, ddb_resource):
        _repo(ddb_resource).create_prompt(_meta(), _draft())
        assert _repo(ddb_resource, "t-other").list_prompts() == ([], None)
