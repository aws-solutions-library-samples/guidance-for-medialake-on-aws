"""Integration tests for PromptService (real repository on moto + fake gateways).

The two paths that matter are publish and compile. Publish is where every check
must happen, because a version cannot be edited afterwards; compile is where the
provider-agnostic boundary is either honoured or leaked.

"""

from __future__ import annotations

from typing import Any

import pytest
from domain.errors import (
    AliasNotFoundError,
    AmbiguousPromptReferenceError,
    BindingGateError,
    CannotDeleteLatestAliasError,
    CostGateError,
    DeprecatedVersionAliasError,
    InvalidSlugError,
    OutputContractError,
    PromptArchivedError,
    PromptNotFoundError,
    PromptReferencedError,
    PromptSlugExistsError,
    SlotValidationError,
    SystemPromptReadOnlyError,
    TemplateSyntaxError,
    VersionNotFoundError,
)
from domain.models import (
    EnforcementMode,
    PromptStatus,
    SegmentContentType,
    SegmentRole,
    VersionStatus,
)
from domain.services import PromptService
from infra.repositories import PromptRepository

from shared_utilities.exceptions import CircuitBreakerOpenError

TEST_USER_ID = "u-test"
TENANT = "t-test"
TABLE = "test-prompts-table"

RESOLVED_SCHEMA = {
    "type": "object",
    "required": ["summary"],
    "properties": {"summary": {"type": "string"}},
}


class FakeSchemaGateway:
    """Stands in for the Schema Service; records what was pinned."""

    def __init__(self, *, raises: Exception | None = None):
        self.calls: list[tuple[str, str, int]] = []
        self._raises = raises

    def resolve(self, *, block_id, major):
        self.calls.append((block_id, major))
        if self._raises is not None:
            raise self._raises
        return RESOLVED_SCHEMA


class FakePipelinesGateway:
    """``referencing`` is a list (any ref) or a dict keyed by the ref asked about."""

    def __init__(self, referencing=None, raises=False):
        self._referencing = referencing or []
        self._raises = raises
        self.asked: list[str] = []

    def references_prompt(self, tenant_id, prompt_id):
        self.asked.append(prompt_id)
        if self._raises:
            raise CircuitBreakerOpenError("pipelines")
        if isinstance(self._referencing, dict):
            return self._referencing.get(prompt_id, [])
        return self._referencing


class RecordingPublisher:
    """Captures published events so the tests can assert on the contract."""

    def __init__(self):
        self.events: list[Any] = []

    def __call__(self, event):
        self.events.append(event)

    def of_type(self, detail_type: str) -> list[Any]:
        return [e for e in self.events if getattr(e, "detail_type", "") == detail_type]


@pytest.fixture
def publisher(monkeypatch):
    import domain.services as services_module

    recorder = RecordingPublisher()
    monkeypatch.setattr(services_module, "publish_event", recorder)
    return recorder


def _service(ddb, *, pipelines=None, schema=None, max_pass_count=6) -> PromptService:
    repo = PromptRepository(TABLE, TENANT, dynamodb_resource=ddb)
    return PromptService(
        repo,
        schema_gateway=schema if schema is not None else FakeSchemaGateway(),
        pipelines_gateway=pipelines or FakePipelinesGateway(),
        max_pass_count=max_pass_count,
    )


def _text_content(body: str = "Hello {{name}}", **kw) -> dict[str, Any]:
    base: dict[str, Any] = {
        "segments": [{"segment_id": "s1", "role": "user", "template_body": body}],
        "slots": [{"name": "name", "required": True}],
    }
    base.update(kw)
    return base


def _create(service: PromptService, *, name: str = "My Prompt", content=None) -> str:
    meta = service.create_prompt(
        name=name,
        description="",
        tags=[],
        team_id=None,
        draft_content=content if content is not None else _text_content(),
        user_id=TEST_USER_ID,
    )
    return meta.prompt_id


def _publish(service: PromptService, prompt_id: str, release_notes: str = "v"):
    return service.publish_version(prompt_id, release_notes, TEST_USER_ID)


# ---------------------------------------------------------------------------
# Create / read / update
# ---------------------------------------------------------------------------


class TestCreatePrompt:
    def test_creates_a_draft_status_prompt(self, ddb_resource):
        service = _service(ddb_resource)
        meta = service.create_prompt(
            name="My Prompt",
            description="does things",
            tags=["ads"],
            team_id="team-1",
            draft_content=_text_content(),
            user_id=TEST_USER_ID,
        )
        assert meta.status == PromptStatus.DRAFT
        assert meta.latest_published_version is None
        assert meta.slug == "my-prompt"
        assert meta.owner == TEST_USER_ID

    def test_a_new_prompt_is_not_resolvable(self, ddb_resource):
        """No published version means no alias to resolve — draft is not active."""
        service = _service(ddb_resource)
        prompt_id = _create(service)
        with pytest.raises(AliasNotFoundError):
            service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})

    def test_derives_capabilities_at_create(self, ddb_resource):
        service = _service(ddb_resource)
        meta = service.create_prompt(
            name="Vision",
            description="",
            tags=[],
            team_id=None,
            draft_content={
                "segments": [
                    {"segment_id": "s1", "role": "system", "template_body": "You analyze"},
                    {
                        "segment_id": "s2",
                        "role": "user",
                        "content_type": "image_ref",
                        "media_url": "s3://bucket/key.png",
                    },
                ]
            },
            user_id=TEST_USER_ID,
        )
        assert meta.capability_requirements.needs_roles is True
        assert meta.capability_requirements.needs_multimodal is True

    def test_empty_draft_is_allowed(self, ddb_resource):
        service = _service(ddb_resource)
        meta = service.create_prompt(
            name="Blank",
            description="",
            tags=[],
            team_id=None,
            draft_content=None,
            user_id=TEST_USER_ID,
        )
        assert service.get_draft(meta.prompt_id).segments == []

    def test_publishes_prompt_created(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        _create(service)
        [event] = publisher.of_type("PromptCreated")
        assert event.name == "My Prompt"
        assert event.created_by == TEST_USER_ID


class TestGetPrompt:
    def test_missing_prompt_raises(self, ddb_resource):
        with pytest.raises(PromptNotFoundError):
            _service(ddb_resource).get_prompt("ghost")

    def test_round_trip(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert service.get_prompt(prompt_id).name == "My Prompt"


class TestUpdateMetadata:
    def test_updates_description(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert (
            service.update_metadata(prompt_id, {"description": "new"}, "u-2").description == "new"
        )

    def test_rename_reslugs(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        updated = service.update_metadata(prompt_id, {"name": "Brand New Name"}, TEST_USER_ID)
        assert updated.name == "Brand New Name"
        assert updated.slug == "brand-new-name"

    def test_renaming_to_the_same_name_is_a_no_op(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert service.update_metadata(prompt_id, {"name": "My Prompt"}, TEST_USER_ID).name == (
            "My Prompt"
        )

    def test_system_prompts_are_read_only(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.repository.update_meta(prompt_id, {"owner": "system"}, TEST_USER_ID)
        with pytest.raises(SystemPromptReadOnlyError):
            service.update_metadata(prompt_id, {"description": "x"}, TEST_USER_ID)

    def test_publishes_prompt_updated_with_changed_fields(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.update_metadata(prompt_id, {"description": "x", "name": "Renamed"}, TEST_USER_ID)
        [event] = publisher.of_type("PromptUpdated")
        assert set(event.updated_fields) >= {"description", "name"}


class TestNameHistoryAndSnapshots:
    """The name is a label; identity is the id. Versions and the timeline make a
    rename explainable without ever rewriting what was already written."""

    def test_version_snapshots_the_name_and_slug_at_publish(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Pegasus News Segments")
        v1 = _publish(service, prompt_id)
        assert (v1.name, v1.slug) == ("Pegasus News Segments", "pegasus-news-segments")

    def test_rename_after_publish_keeps_the_old_snapshot_and_records_history(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Pegasus News Segments")
        _publish(service, prompt_id)
        service.update_metadata(prompt_id, {"name": "News Story Segmentation"}, TEST_USER_ID)
        v2 = _publish(service, prompt_id)
        v1 = service.repository.get_version(prompt_id, 1)
        assert v1.name == "Pegasus News Segments"
        assert v2.name == "News Story Segmentation"
        # The slug froze at first publish, so both versions share the coordinate.
        assert v1.slug == v2.slug == "pegasus-news-segments"
        history = service.name_history(prompt_id)
        assert [(h["revision"], h["name"], h["reason"]) for h in history] == [
            (1, "Pegasus News Segments", "created"),
            (2, "News Story Segmentation", "renamed"),
        ]
        assert service.get_prompt(prompt_id).name_revision == 2

    def test_compile_carries_the_current_name_and_slug(self, ddb_resource):
        """The Models service snapshots these onto the invocation (nameAtWrite)."""
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Pegasus News Segments")
        _publish(service, prompt_id)
        service.update_metadata(prompt_id, {"name": "News Story Segmentation"}, TEST_USER_ID)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert (result.name, result.slug) == ("News Story Segmentation", "pegasus-news-segments")
        draft = service.compile_draft(prompt_id, {"name": "x"})
        assert draft.name == "News Story Segmentation"

    def test_name_history_of_unknown_prompt_is_not_found(self, ddb_resource):
        service = _service(ddb_resource)
        with pytest.raises(PromptNotFoundError):
            service.name_history("01M3DPF5QVE85DQ512P6KMSZPW")


class TestDuplicatePrompt:
    def test_copies_the_published_version_when_one_exists(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.update_draft(
            prompt_id,
            _text_content("Draft only {{name}}"),
            TEST_USER_ID,
            expected_updated_at=None,
        )

        copy = service.duplicate_prompt(prompt_id, TEST_USER_ID, new_name="Copy")
        assert service.get_draft(copy.prompt_id).segments[0].template_body == "Hello {{name}}"

    def test_copies_the_draft_when_nothing_is_published(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, content=_text_content("Unpublished {{name}}"))
        copy = service.duplicate_prompt(prompt_id, TEST_USER_ID, new_name="Copy")
        assert service.get_draft(copy.prompt_id).segments[0].template_body == "Unpublished {{name}}"

    def test_the_copy_starts_unpublished(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        copy = service.duplicate_prompt(prompt_id, TEST_USER_ID, new_name="Copy")
        assert copy.status == PromptStatus.DRAFT
        assert copy.latest_published_version is None


# ---------------------------------------------------------------------------
# Draft
# ---------------------------------------------------------------------------


class TestDraft:
    def test_update_returns_the_saved_draft_and_validation(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        draft, validation = service.update_draft(
            prompt_id, _text_content("Hi {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        assert draft.segments[0].template_body == "Hi {{name}}"
        assert validation.valid is True

    def test_an_undefined_slot_reports_but_still_saves(self, ddb_resource):
        """An author must be able to save work in progress and see what's broken."""
        service = _service(ddb_resource)
        prompt_id = _create(service)
        draft, validation = service.update_draft(
            prompt_id,
            {"segments": [{"segment_id": "s1", "template_body": "{{ghost}}"}], "slots": []},
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert validation.valid is False
        assert any("ghost" in e.message for e in validation.errors)
        assert service.get_draft(prompt_id).segments[0].template_body == "{{ghost}}"

    def test_an_unused_slot_is_a_warning(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _, validation = service.update_draft(
            prompt_id,
            {
                "segments": [{"segment_id": "s1", "template_body": "static"}],
                "slots": [{"name": "x"}],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert validation.valid is True
        assert any("x" in w.message for w in validation.warnings)

    def test_facets_track_the_draft_while_unpublished(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.update_draft(
            prompt_id,
            {
                "category": "video_analysis",
                "modality_io": {"input": ["video"], "output": ["json"]},
                "segments": [{"segment_id": "s1", "template_body": "Describe"}],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        meta = service.get_prompt(prompt_id)
        assert meta.category.value == "video_analysis"
        assert meta.capability_requirements.needs_time_based_segmentation is True

    def test_facets_freeze_once_a_version_exists(self, ddb_resource):
        """After publish the catalog describes what's resolvable, not the draft."""
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.update_draft(
            prompt_id,
            {
                "category": "video_analysis",
                "segments": [{"segment_id": "s1", "template_body": "Describe"}],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert service.get_prompt(prompt_id).category.value == "chat"

    def test_shape_errors_are_raised_not_reported(self, ddb_resource):
        """A duplicate segment id makes the draft unrepresentable, so it must raise."""
        service = _service(ddb_resource)
        prompt_id = _create(service)
        with pytest.raises(Exception):  # noqa: B017 — SegmentValidation family
            service.update_draft(
                prompt_id,
                {
                    "segments": [
                        {"segment_id": "dup", "template_body": "a"},
                        {"segment_id": "dup", "template_body": "b"},
                    ]
                },
                TEST_USER_ID,
                expected_updated_at=None,
            )

    def test_awaiting_bindings_surface_as_warnings(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _, validation = service.update_draft(
            prompt_id,
            {
                "segments": [{"segment_id": "s1", "template_body": "x"}],
                "template_variables": [
                    {"name": "body", "substitute_into": "segments[0].template_body"}
                ],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert any(w.code == "PROMPTS-021" for w in validation.warnings)

    def test_unsubstituted_template_ref_is_a_publish_blocking_error(self, ddb_resource):
        """A ``{{ref:…}}`` that survived import must not be publishable.

        It is an error, not a warning: in ``schemaRef.blockId`` it would be stored
        as the literal placeholder and every compile would then fail to resolve a
        schema that does not exist, in a media URL it would be sent to a model.
        """
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _, validation = service.update_draft(
            prompt_id,
            {
                "segments": [{"segment_id": "s1", "template_body": "x"}],
                "output_contract": {
                    "schema_ref": {"block_id": "{{ref:schema.review.output}}", "major": 1}
                },
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert validation.valid is False
        ref_errors = [e for e in validation.errors if e.code == "PROMPTS-025"]
        assert len(ref_errors) == 1
        assert ref_errors[0].field == "output_contract.schema_ref.block_id"
        with pytest.raises(TemplateSyntaxError):
            service.publish_version(prompt_id, "v1", TEST_USER_ID)

    def test_undeclared_slot_in_media_url_is_reported_like_one_in_a_body(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _, validation = service.update_draft(
            prompt_id,
            {
                "segments": [
                    {
                        "segment_id": "frame",
                        "content_type": "image_ref",
                        "media_url": "{{image_url}}",
                    },
                    {"segment_id": "ask", "template_body": "Describe it."},
                ],
                "slots": [],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert validation.valid is False
        assert any(
            "image_url" in e.message and "not declared" in e.message for e in validation.errors
        )

    def test_validate_draft_reads_the_stored_draft(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert service.validate_draft(prompt_id).valid is True

    def test_get_draft_for_a_missing_prompt_raises(self, ddb_resource):
        with pytest.raises(PromptNotFoundError):
            _service(ddb_resource).get_draft("ghost")


class TestCompileDraft:
    def test_previews_without_persisting(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        result = service.compile_draft(prompt_id, {"name": "World"})
        assert result.version == 0
        assert result.ir.messages[0].parts[0].text == "Hello World"

    def test_preview_ignores_the_cost_gate(self, ddb_resource):
        """Blocking a preview on a gate hides the very output that explains it."""
        service = _service(ddb_resource, max_pass_count=2)
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={
                    "json_schema": {"type": "object"},
                    "enforcement_mode": "segment_definition_array",
                    "pass_count": 3,
                    "segment_definitions": [
                        {"name": "a", "fields": {"x": {"type": "string"}}},
                        {"name": "b", "fields": {"y": {"type": "number"}}},
                        {"name": "c", "fields": {"z": {"type": "boolean"}}},
                    ],
                }
            ),
        )
        assert service.compile_draft(prompt_id, {"name": "x"}) is not None

    def test_preview_ignores_the_binding_gate(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [{"segment_id": "s1", "template_body": "x"}],
                "template_variables": [
                    {"name": "body", "substitute_into": "segments[0].template_body"}
                ],
            },
        )
        result = service.compile_draft(prompt_id, {})
        assert [b["placeholder"] for b in result.awaiting_bindings] == ["body"]

    def test_preview_honours_history(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(
                invocation_context={"history_policy": {"kind": "full"}},
            ),
        )
        result = service.compile_draft(
            prompt_id,
            {"name": "x"},
            history=[{"role": "user", "text": "earlier"}],
        )
        texts = [p.text for m in result.ir.messages for p in m.parts]
        assert "earlier" in texts


# ---------------------------------------------------------------------------
# Publish
# ---------------------------------------------------------------------------


class TestPublish:
    def test_freezes_version_one(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        version = _publish(service, prompt_id, "first cut")

        assert version.version == 1
        assert version.status == VersionStatus.PUBLISHED
        assert version.release_notes == "first cut"
        assert service.get_prompt(prompt_id).status == PromptStatus.ACTIVE

    def test_versions_increment(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert [_publish(service, prompt_id).version for _ in range(3)] == [1, 2, 3]

    def test_the_draft_is_rebased_onto_the_new_version(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        assert service.get_draft(prompt_id).base_version == 1

    def test_derived_capabilities_are_frozen_onto_the_version(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [
                    {"segment_id": "s1", "role": "system", "template_body": "Analyze"},
                    {
                        "segment_id": "s2",
                        "role": "user",
                        "content_type": "video_ref",
                        "media_url": "s3://b/v.mp4",
                    },
                ],
                "modality_io": {"input": ["video"], "output": ["timecoded_segments"]},
            },
        )
        version = _publish(service, prompt_id)
        assert version.capability_requirements.needs_roles is True
        assert version.capability_requirements.needs_multimodal is True
        assert version.capability_requirements.needs_time_based_segmentation is True

    def test_a_template_syntax_error_blocks_publish(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service, content={"segments": [{"segment_id": "s1", "template_body": "{{#if a}}x"}]}
        )
        with pytest.raises(TemplateSyntaxError):
            _publish(service, prompt_id)

    def test_an_undefined_slot_blocks_publish(self, ddb_resource):
        """Reported on a draft, fatal at publish — the version cannot be fixed later."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service, content={"segments": [{"segment_id": "s1", "template_body": "{{ghost}}"}]}
        )
        with pytest.raises(TemplateSyntaxError):
            _publish(service, prompt_id)

    def test_substitution_happens_before_the_freeze(self, ddb_resource):
        """The version records the shape it was published with, not the template."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [{"segment_id": "s1", "template_body": "placeholder"}],
                "template_variables": [
                    {
                        "name": "body",
                        "substitute_into": "segments[0].template_body",
                        "value": "substituted",
                    }
                ],
            },
        )
        version = _publish(service, prompt_id)
        assert version.segments[0].template_body == "substituted"

    def test_the_draft_keeps_its_template_variables(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [{"segment_id": "s1", "template_body": "placeholder"}],
                "template_variables": [
                    {
                        "name": "body",
                        "substitute_into": "segments[0].template_body",
                        "value": "substituted",
                    }
                ],
            },
        )
        _publish(service, prompt_id)
        draft = service.get_draft(prompt_id)
        assert draft.segments[0].template_body == "placeholder"
        assert draft.template_variables[0].name == "body"

    def test_an_unbound_required_variable_blocks_publish(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [{"segment_id": "s1", "template_body": "x"}],
                "template_variables": [
                    {"name": "body", "substitute_into": "segments[0].template_body"}
                ],
            },
        )
        with pytest.raises(BindingGateError) as exc:
            _publish(service, prompt_id)
        assert exc.value.awaiting_bindings[0]["placeholder"] == "body"

    def test_an_unbound_guardrail_does_not_block_publish(self, ddb_resource):
        """A guardrail is tenant-local, resolved at invocation, not at publish."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(invocation_context={"guardrail_ref": "$tenant_guardrail"}),
        )
        assert _publish(service, prompt_id).version == 1

    def test_the_cost_gate_blocks_an_expensive_contract(self, ddb_resource):
        service = _service(ddb_resource, max_pass_count=2)
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={
                    "json_schema": {"type": "object"},
                    "enforcement_mode": "segment_definition_array",
                    "pass_count": 3,
                    "segment_definitions": [
                        {"name": "a", "fields": {"x": {"type": "string"}}},
                        {"name": "b", "fields": {"y": {"type": "number"}}},
                        {"name": "c", "fields": {"z": {"type": "boolean"}}},
                    ],
                }
            ),
        )
        with pytest.raises(CostGateError) as exc:
            _publish(service, prompt_id)
        assert exc.value.pass_count == 3
        assert exc.value.threshold == 2

    def test_a_contract_at_the_threshold_publishes(self, ddb_resource):
        service = _service(ddb_resource, max_pass_count=2)
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={
                    "json_schema": {"type": "object"},
                    "enforcement_mode": "segment_definition_array",
                    "pass_count": 2,
                    "segment_definitions": [
                        {"name": "a", "fields": {"x": {"type": "string"}}},
                        {"name": "b", "fields": {"y": {"type": "number"}}},
                    ],
                }
            ),
        )
        assert _publish(service, prompt_id).version == 1

    def test_pinned_schemas_are_resolved_at_publish(self, ddb_resource):
        """Publish fails closed rather than freezing a version that cannot compile."""
        schema = FakeSchemaGateway()
        service = _service(ddb_resource, schema=schema)
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={"schema_ref": {"block_id": "sch-1", "major": 2}}
            ),
        )
        _publish(service, prompt_id)
        assert ("sch-1", 2) in schema.calls

    def test_an_unresolvable_schema_blocks_publish(self, ddb_resource):
        service = _service(
            ddb_resource, schema=FakeSchemaGateway(raises=OutputContractError("gone"))
        )
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={"schema_ref": {"block_id": "sch-missing", "major": 1}}
            ),
        )
        with pytest.raises(OutputContractError):
            _publish(service, prompt_id)

    def test_tool_schema_refs_are_resolved_at_publish(self, ddb_resource):
        schema = FakeSchemaGateway()
        service = _service(ddb_resource, schema=schema)
        prompt_id = _create(
            service,
            content=_text_content(
                invocation_context={
                    "tool_bindings": [
                        {
                            "name": "lookup",
                            "schema_ref": {
                                "block_id": "sch-tool",
                                "major": 1,
                            },
                        }
                    ]
                }
            ),
        )
        _publish(service, prompt_id)
        assert ("sch-tool", 1) in schema.calls

    def test_publishes_prompt_version_published(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(
                modality_io={"input": ["text"], "output": ["json"]},
                output_contract={"json_schema": {"type": "object"}, "pass_count": 1},
            ),
        )
        _publish(service, prompt_id)
        [event] = publisher.of_type("PromptVersionPublished")
        assert event.version == 1
        assert event.output_modalities == ["json"]
        assert event.capability_requirements["needs_json_output"] is True
        assert event.pass_count == 1

    def test_publishing_a_system_prompt_is_refused(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.repository.update_meta(prompt_id, {"owner": "system"}, TEST_USER_ID)
        with pytest.raises(SystemPromptReadOnlyError):
            _publish(service, prompt_id)


class TestVersions:
    def test_list_versions_newest_first(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        _publish(service, prompt_id)
        assert [v.version for v in service.list_versions(prompt_id)] == [2, 1]

    def test_get_missing_version_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        with pytest.raises(VersionNotFoundError):
            service.get_version(prompt_id, 9)

    def test_deprecate(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        result = service.deprecate_version(prompt_id, 1, "use v2", TEST_USER_ID)
        assert result.status == VersionStatus.DEPRECATED
        assert result.deprecation_message == "use v2"

    def test_deprecating_a_missing_version_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        with pytest.raises(VersionNotFoundError):
            service.deprecate_version(prompt_id, 9, "x", TEST_USER_ID)

    def test_publishes_version_deprecated(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.deprecate_version(prompt_id, 1, "x", TEST_USER_ID)
        assert publisher.of_type("PromptVersionDeprecated")[0].version == 1


class TestAliases:
    def test_latest_is_managed_automatically(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        _publish(service, prompt_id)
        assert service.list_aliases(prompt_id)["latest"] == 2

    def test_set_alias(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        updated = service.set_alias(prompt_id, "production", 1, TEST_USER_ID)
        assert updated.aliases["production"] == 1

    def test_alias_to_a_missing_version_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        with pytest.raises(VersionNotFoundError):
            service.set_alias(prompt_id, "production", 5, TEST_USER_ID)

    def test_alias_to_a_deprecated_version_is_refused(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.deprecate_version(prompt_id, 1, "x", TEST_USER_ID)
        with pytest.raises(DeprecatedVersionAliasError):
            service.set_alias(prompt_id, "production", 1, TEST_USER_ID)

    def test_delete_alias(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.set_alias(prompt_id, "canary", 1, TEST_USER_ID)
        assert "canary" not in service.delete_alias(prompt_id, "canary", TEST_USER_ID).aliases

    def test_latest_cannot_be_deleted(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        with pytest.raises(CannotDeleteLatestAliasError):
            service.delete_alias(prompt_id, "latest", TEST_USER_ID)

    def test_deleting_an_unknown_alias_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        with pytest.raises(AliasNotFoundError):
            service.delete_alias(prompt_id, "ghost", TEST_USER_ID)

    def test_publishes_alias_updated_with_the_previous_pointer(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        _publish(service, prompt_id)
        service.set_alias(prompt_id, "production", 1, TEST_USER_ID)
        service.set_alias(prompt_id, "production", 2, TEST_USER_ID)
        events = publisher.of_type("PromptAliasUpdated")
        assert events[-1].previous_version == 1
        assert events[-1].new_version == 2


# ---------------------------------------------------------------------------
# Compile
# ---------------------------------------------------------------------------


class TestCompile:
    def test_resolves_latest_by_default(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.update_draft(
            prompt_id, _text_content("Second {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        _publish(service, prompt_id)

        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.version == 2
        assert result.alias == "latest"
        assert result.ir.messages[0].parts[0].text == "Second x"

    def test_resolves_a_named_alias(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.set_alias(prompt_id, "production", 1, TEST_USER_ID)
        result = service.compile(
            prompt_id, alias="production", version=None, slot_values={"name": "x"}
        )
        assert result.version == 1

    def test_an_explicit_version_wins_over_the_alias(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias="latest", version=1, slot_values={"name": "x"})
        assert result.version == 1

    def test_unknown_alias_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        with pytest.raises(AliasNotFoundError):
            service.compile(prompt_id, alias="ghost", version=None, slot_values={"name": "x"})

    def test_unknown_version_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        with pytest.raises(VersionNotFoundError):
            service.compile(prompt_id, alias=None, version=9, slot_values={"name": "x"})

    def test_archived_prompts_cannot_be_compiled(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        with pytest.raises(PromptArchivedError):
            service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})

    def test_a_missing_required_slot_raises(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        with pytest.raises(SlotValidationError):
            service.compile(prompt_id, alias=None, version=None, slot_values={})

    def test_carries_the_gating_inputs_for_the_models_service(self, ddb_resource):
        """The compile result must be self-sufficient — no callbacks to read internals."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(
                modality_io={"input": ["text"], "output": ["json"]},
                output_contract={
                    "schema_ref": {"block_id": "sch-1", "major": 1},
                    "enforcement_mode": "native_structured_output",
                },
                invocation_context={
                    "invocation_mode": "agent_step",
                    "tool_bindings": [
                        {
                            "name": "lookup",
                            "description": "look things up",
                            "input_schema": {"type": "object"},
                        }
                    ],
                },
            ),
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})

        assert result.capability_requirements.needs_tool_use is True
        assert result.capability_requirements.needs_json_output is True
        assert result.output_contract.enforcement_mode == EnforcementMode.NATIVE_STRUCTURED_OUTPUT
        assert result.resolved_output_schema == RESOLVED_SCHEMA
        assert result.tool_definitions == [
            {
                "name": "lookup",
                "description": "look things up",
                "input_schema": {"type": "object"},
            }
        ]
        assert result.invocation_context.invocation_mode.value == "agent_step"

    def test_a_tool_without_a_schema_gets_an_empty_object(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(invocation_context={"tool_bindings": [{"name": "ping"}]}),
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.tool_definitions[0]["input_schema"] == {"type": "object", "properties": {}}

    def test_an_inline_contract_schema_is_returned_as_is(self, ddb_resource):
        service = _service(ddb_resource)
        inline = {"type": "object", "properties": {"a": {"type": "string"}}}
        prompt_id = _create(
            service,
            content=_text_content(
                output_contract={"json_schema": inline, "enforcement_mode": "prompt_instructed"}
            ),
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.resolved_output_schema == inline

    def test_no_contract_means_no_resolved_schema(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.output_contract is None
        assert result.resolved_output_schema is None

    def test_a_schema_ref_segment_is_rendered_into_the_prompt(self, ddb_resource):
        """The output contract's other mechanism: the schema becomes prompt text, not a contract."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [
                    {
                        "segment_id": "s1",
                        "content_type": "schema_ref",
                        "schema_ref": {
                            "block_id": "sch-1",
                            "major": 1,
                        },
                        "render_as": "json_schema_verbatim",
                    }
                ]
            },
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={})
        text = result.ir.messages[0].parts[0].text
        assert '"summary"' in text
        assert result.output_contract is None

    def test_unresolved_guardrails_surface_in_awaiting_bindings(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(invocation_context={"guardrail_ref": "$tenant_guardrail"}),
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.awaiting_bindings[0]["binding_type"] == "guardrail"

    def test_redacted_slots_are_reported(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [{"segment_id": "s1", "template_body": "Contact {{email}}"}],
                "slots": [{"name": "email", "pii_policy": "redact", "required": True}],
            },
        )
        _publish(service, prompt_id)
        result = service.compile(
            prompt_id, alias=None, version=None, slot_values={"email": "a@b.com"}
        )
        assert result.redacted_slots == ["email"]
        assert "a@b.com" not in result.ir.messages[0].parts[0].text

    def test_the_ir_names_no_provider_fields(self, ddb_resource):
        """If a field here names a provider concept, the boundary has leaked."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [
                    {
                        "segment_id": "s1",
                        "content_type": "video_ref",
                        "media_url": "s3://bucket/clip.mp4",
                    }
                ]
            },
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={})
        part = result.ir.messages[0].parts[0]
        assert part.type == SegmentContentType.VIDEO_REF
        assert part.media_type == "video"
        dumped = part.model_dump()
        for provider_field in ("source", "inlineData", "image_url", "bytes"):
            assert provider_field not in dumped

    def test_roleless_segments_stay_roleless(self, ddb_resource):
        """fal.ai and Pegasus have no role concept; ``none`` must survive the IR."""
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={"segments": [{"segment_id": "s1", "role": "none", "template_body": "A cat"}]},
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={})
        assert result.ir.messages[0].role == SegmentRole.NONE

    def test_entity_anchors_reach_the_top_level(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content={
                "segments": [
                    {
                        "segment_id": "s1",
                        "content_type": "entity_ref",
                        "template_body": "Is <@alice> present?",
                        "entity_refs": [{"name": "alice", "media_url": "s3://b/alice.png"}],
                    }
                ]
            },
        )
        _publish(service, prompt_id)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={})
        assert [a.name for a in result.ir.entity_anchors] == ["alice"]

    def test_history_is_folded_in_per_policy(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(
            service,
            content=_text_content(
                invocation_context={"history_policy": {"kind": "windowed", "window": 1}}
            ),
        )
        _publish(service, prompt_id)
        result = service.compile(
            prompt_id,
            alias=None,
            version=None,
            slot_values={"name": "x"},
            history=[
                {"role": "user", "text": "old"},
                {"role": "user", "text": "recent"},
            ],
        )
        texts = [p.text for m in result.ir.messages for p in m.parts]
        assert "recent" in texts
        assert "old" not in texts

    def test_publishes_prompt_compiled_for_usage_attribution(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.compile(
            prompt_id,
            alias=None,
            version=None,
            slot_values={"name": "x"},
            requested_by="u-caller",
        )
        [event] = publisher.of_type("PromptCompiled")
        assert event.prompt_id == prompt_id
        assert event.version == 1
        assert event.requested_by == "u-caller"

    def test_a_failed_event_publish_does_not_fail_the_compile(self, ddb_resource, monkeypatch):
        """Event publishing is fire-and-forget; a bus outage must not break invocation."""
        import domain.services as services_module

        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)

        def boom(_event):
            raise RuntimeError("bus down")

        monkeypatch.setattr(services_module, "publish_event", boom)
        result = service.compile(prompt_id, alias=None, version=None, slot_values={"name": "x"})
        assert result.ir.messages[0].parts[0].text == "Hello x"


# ---------------------------------------------------------------------------
# Archive / restore
# ---------------------------------------------------------------------------


class TestArchive:
    def test_archives_and_schedules_a_purge(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        archived = service.archive_prompt(prompt_id, TEST_USER_ID)
        assert archived.status == PromptStatus.ARCHIVED
        assert archived.deleted_by == TEST_USER_ID
        assert archived.scheduled_purge_at is not None

    def test_archiving_twice_is_idempotent(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        assert service.archive_prompt(prompt_id, TEST_USER_ID).status == PromptStatus.ARCHIVED

    def test_a_referenced_prompt_cannot_be_archived(self, ddb_resource):
        service = _service(ddb_resource, pipelines=FakePipelinesGateway(referencing=["pl-1"]))
        prompt_id = _create(service)
        with pytest.raises(PromptReferencedError):
            service.archive_prompt(prompt_id, TEST_USER_ID)
        assert service.get_prompt(prompt_id).status != PromptStatus.ARCHIVED

    def test_archive_fails_closed_when_pipelines_is_unreachable(self, ddb_resource):
        """Never archive blind: an unknown reference set is treated as a reference."""
        service = _service(ddb_resource, pipelines=FakePipelinesGateway(raises=True))
        prompt_id = _create(service)
        with pytest.raises(CircuitBreakerOpenError):
            service.archive_prompt(prompt_id, TEST_USER_ID)

    def test_publishes_prompt_archived(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        assert publisher.of_type("PromptArchived")[0].archived_by == TEST_USER_ID


class TestRestore:
    def test_restores_an_unpublished_prompt_to_draft(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        assert service.restore_prompt(prompt_id, TEST_USER_ID).status == PromptStatus.DRAFT

    def test_restores_a_published_prompt_to_active(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        _publish(service, prompt_id)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        assert service.restore_prompt(prompt_id, TEST_USER_ID).status == PromptStatus.ACTIVE

    def test_clears_the_archive_markers(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        restored = service.restore_prompt(prompt_id, TEST_USER_ID)
        assert restored.deleted_at is None
        assert restored.scheduled_purge_at is None

    def test_restoring_a_live_prompt_is_a_no_op(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        assert service.restore_prompt(prompt_id, TEST_USER_ID).status == PromptStatus.DRAFT

    def test_publishes_prompt_restored(self, ddb_resource, publisher):
        service = _service(ddb_resource)
        prompt_id = _create(service)
        service.archive_prompt(prompt_id, TEST_USER_ID)
        service.restore_prompt(prompt_id, TEST_USER_ID)
        assert publisher.of_type("PromptRestored")[0].restored_by == TEST_USER_ID


# ---------------------------------------------------------------------------
# Slug references
# ---------------------------------------------------------------------------


class TestSlugReferences:
    """A slug is a stable, tenant-unique reference resolvable wherever an id is."""

    def test_derived_slug_is_disambiguated_never_refused(self, ddb_resource):
        service = _service(ddb_resource)
        a = _create(service, name="Foo Bar")
        b = _create(service, name="Foo-Bar")  # distinct name, same base slug
        assert service.get_prompt(a).slug == "foo-bar"
        assert service.get_prompt(b).slug == "foo-bar-2"

    def test_authored_slug_is_taken_verbatim(self, ddb_resource):
        service = _service(ddb_resource)
        meta = service.create_prompt(
            name="Product Shot Description",
            slug="product-shot-description",
            description="",
            tags=[],
            team_id=None,
            draft_content=_text_content(),
            user_id=TEST_USER_ID,
        )
        assert meta.slug == "product-shot-description"

    def test_authored_slug_collision_is_refused_not_disambiguated(self, ddb_resource):
        """The author chose it because something will bind it; a silent -2 would
        break that binding at the first compile."""
        service = _service(ddb_resource)
        _create(service, name="Existing")  # derives slug "existing"
        with pytest.raises(PromptSlugExistsError):
            service.create_prompt(
                name="Another Name",
                slug="existing",
                description="",
                tags=[],
                team_id=None,
                draft_content=_text_content(),
                user_id=TEST_USER_ID,
            )

    @pytest.mark.parametrize(
        "bad", ["Has Upper", "-leading", "trailing-", "double--dash", "a" * 61]
    )
    def test_authored_slug_grammar_is_enforced(self, ddb_resource, bad):
        service = _service(ddb_resource)
        with pytest.raises(InvalidSlugError):
            service.create_prompt(
                name="X",
                slug=bad,
                description="",
                tags=[],
                team_id=None,
                draft_content=_text_content(),
                user_id=TEST_USER_ID,
            )

    def test_resolves_by_id_and_by_slug_to_the_same_prompt(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Speaker Names")
        assert service.resolve_prompt_id(prompt_id) == prompt_id
        assert service.resolve_prompt_id("speaker-names") == prompt_id

    def test_id_wins_over_a_slug_of_the_same_spelling(self, ddb_resource):
        """Template-seeded prompts have slug-shaped ids; they must resolve as
        themselves even if another prompt later derives that slug."""
        from domain.models import Draft, PromptMetadata, PromptStatus

        service = _service(ddb_resource)
        repo = service.repository
        seeded = PromptMetadata(
            prompt_id="image-topic-summary",
            tenant_id=TENANT,
            name="Image Topic Summary (seeded)",
            slug="image-topic-summary-seeded",
            status=PromptStatus.ACTIVE,
            owner="cdk-seed",
        )
        repo.create_prompt(seeded, Draft(prompt_id="image-topic-summary", tenant_id=TENANT))
        other = _create(service, name="Image Topic Summary")  # derives slug image-topic-summary
        assert service.get_prompt(other).slug == "image-topic-summary"
        assert service.resolve_prompt_id("image-topic-summary") == "image-topic-summary"

    def test_unknown_reference_is_not_found(self, ddb_resource):
        service = _service(ddb_resource)
        with pytest.raises(PromptNotFoundError):
            service.resolve_prompt_id("no-such-prompt")
        with pytest.raises(PromptNotFoundError):
            service.resolve_prompt_id("NOT_A_SLUG_OR_ID!")

    def test_rename_before_publish_moves_the_slug(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Untitled")
        service.update_metadata(prompt_id, {"name": "Lower Third Extraction"}, TEST_USER_ID)
        assert service.get_prompt(prompt_id).slug == "lower-third-extraction"
        assert service.resolve_prompt_id("lower-third-extraction") == prompt_id
        with pytest.raises(PromptNotFoundError):
            service.resolve_prompt_id("untitled")

    def test_rename_after_publish_freezes_the_slug(self, ddb_resource):
        """A bound reference must survive a rename."""
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Original Name")
        _publish(service, prompt_id)
        service.update_metadata(prompt_id, {"name": "Marketing Renamed It"}, TEST_USER_ID)
        meta = service.get_prompt(prompt_id)
        assert meta.name == "Marketing Renamed It"
        assert meta.slug == "original-name"
        assert service.resolve_prompt_id("original-name") == prompt_id

    def test_compile_by_slug_renders_the_published_version(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, name="Greeter")
        _publish(service, prompt_id)
        result = service.compile(
            service.resolve_prompt_id("greeter"),
            alias=None,
            version=None,
            slot_values={"name": "Ada"},
        )
        assert result.prompt_id == prompt_id
        assert "Hello Ada" in [p.text for m in result.ir.messages for p in m.parts]

    def test_pre_marker_prompt_resolves_by_catalog_and_self_heals(self, ddb_resource):
        """Prompts created before slug markers existed have a ``slug`` attribute
        and no ``PROMPTSLUG#`` row. Resolution finds them anyway, then claims the
        marker so the next resolution is a key read."""
        from domain.models import Draft, PromptMetadata

        service = _service(ddb_resource)
        repo = service.repository
        legacy = PromptMetadata(
            prompt_id="01LEGACY", tenant_id=TENANT, name="Legacy", slug="legacy", owner="u"
        )
        repo.create_prompt(legacy, Draft(prompt_id="01LEGACY", tenant_id=TENANT))
        # Simulate the pre-marker world by removing the marker create_prompt wrote.
        repo.table.delete_item(Key={"PK": f"TENANT#{TENANT}", "SK": "PROMPTSLUG#legacy"})
        assert repo.get_prompt_id_by_slug("legacy") is None

        assert service.resolve_prompt_id("legacy") == "01LEGACY"
        assert repo.get_prompt_id_by_slug("legacy") == "01LEGACY"

    def test_two_pre_marker_prompts_sharing_a_slug_are_ambiguous(self, ddb_resource):
        from domain.models import Draft, PromptMetadata

        service = _service(ddb_resource)
        repo = service.repository
        for pid, name in (("01AAA", "Dup A"), ("01BBB", "Dup B")):
            repo.create_prompt(
                PromptMetadata(
                    prompt_id=pid, tenant_id=TENANT, name=name, slug=f"dup-{pid}", owner="u"
                ),
                Draft(prompt_id=pid, tenant_id=TENANT),
            )
            repo.table.delete_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"PROMPTSLUG#dup-{pid}"})
            repo.update_meta(pid, {"slug": "dup"}, "u")
        with pytest.raises(AmbiguousPromptReferenceError) as exc:
            service.resolve_prompt_id("dup")
        assert exc.value.prompt_ids == ["01AAA", "01BBB"]

    def test_archive_asks_pipelines_about_the_slug_too(self, ddb_resource):
        """A pipeline bound by slug must block the archive exactly like one bound by id."""
        gateway = FakePipelinesGateway(referencing={"greeter": ["pipe-by-slug"]})
        service = _service(ddb_resource, pipelines=gateway)
        prompt_id = _create(service, name="Greeter")
        _publish(service, prompt_id)
        with pytest.raises(PromptReferencedError) as exc:
            service.archive_prompt(prompt_id, TEST_USER_ID)
        assert exc.value.referencing_pipelines == ["pipe-by-slug"]
        assert gateway.asked == [prompt_id, "greeter"]


class TestValidateBindings:
    """A consumer's slot names against the prompt's declaration, before it runs."""

    def _content(self):
        return {
            "segments": [
                {"segment_id": "s1", "role": "user", "template_body": "{{topic}} {{tone}} {{n}}"}
            ],
            "slots": [
                {"name": "topic", "required": True},
                {"name": "tone", "required": False, "default": "neutral"},
                {"name": "n", "type": "number", "required": True},
            ],
        }

    def test_reports_unknown_and_missing_required_against_the_published_version(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, content=self._content())
        _publish(service, prompt_id)
        result = service.validate_bindings(
            prompt_id, alias=None, version=None, slot_names=["topic", "typo"]
        )
        assert result.resolved_against == "version"
        assert result.version == 1
        assert result.alias == "latest"
        assert result.unknown_slots == ["typo"]
        assert result.missing_required_slots == ["n"]  # tone has a default, so not missing
        assert not result.valid
        assert {s.name for s in result.slots} == {"topic", "tone", "n"}

    def test_a_complete_binding_is_valid(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, content=self._content())
        _publish(service, prompt_id)
        result = service.validate_bindings(
            prompt_id, alias="latest", version=None, slot_names=["topic", "n"]
        )
        assert result.valid
        assert result.capability_requirements is not None

    def test_an_unpublished_prompt_is_validated_against_its_draft(self, ddb_resource):
        """Bindable while being authored, and while an import has created the
        pipeline before publishing the prompt."""
        service = _service(ddb_resource)
        prompt_id = _create(service, content=self._content())
        result = service.validate_bindings(
            prompt_id, alias=None, version=None, slot_names=["topic", "n"]
        )
        assert result.resolved_against == "draft"
        assert result.version is None
        assert result.valid

    def test_pinned_version_and_missing_alias_follow_compile_semantics(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, content=self._content())
        _publish(service, prompt_id)
        assert (
            service.validate_bindings(prompt_id, alias=None, version=1, slot_names=[]).version == 1
        )
        with pytest.raises(VersionNotFoundError):
            service.validate_bindings(prompt_id, alias=None, version=9, slot_names=[])
        with pytest.raises(AliasNotFoundError):
            service.validate_bindings(prompt_id, alias="production", version=None, slot_names=[])

    def test_archived_prompt_cannot_be_bound(self, ddb_resource):
        service = _service(ddb_resource)
        prompt_id = _create(service, content=self._content())
        service.archive_prompt(prompt_id, TEST_USER_ID)
        with pytest.raises(PromptArchivedError):
            service.validate_bindings(prompt_id, alias=None, version=None, slot_names=[])
