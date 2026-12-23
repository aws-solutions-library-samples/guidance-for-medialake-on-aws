"""Service orchestration: create, draft, publish, labels, resolution, compile, bindings,
archive."""

from __future__ import annotations

import pytest
from domain.errors import (
    ImportOnlyFieldError,
    InsufficientBumpError,
    LabelInUseError,
    LabelMoveNeedsConfirmationError,
    LabelNotFoundError,
    LabelReadOnlyError,
    LimitExceededError,
    MajorPublishNeedsPersonError,
    NoMatchingVersionError,
    OutputContractError,
    PromptArchivedError,
    PromptNotFoundError,
    PromptReferencedError,
    PromptSlugExistsError,
    TemplateSyntaxError,
    VersionImmutableError,
    VersionNotFoundError,
)
from domain.validation import MAX_LABELS

from ._harness import TEST_USER_ID, make_service, text_content


@pytest.fixture
def service(ddb_resource):
    return make_service(ddb_resource)


def create(service, name="Shot", content=None, **kw):
    return service.create_prompt(
        name=name,
        description="",
        tags=[],
        team_id=None,
        draft_content=content if content is not None else text_content(),
        user_id=TEST_USER_ID,
        **kw,
    )


def bind(service, prompt_id, pipeline="p1", node="n1", **ref):
    return service.validate_bindings(
        prompt_id,
        variable_names=["name"],
        binding={"pipeline_id": pipeline, "node_id": node, "pipeline_name": f"Pipe {pipeline}"},
        **ref,
    )


class TestCreate:
    def test_slug_claimed_at_create_and_read_never_writes(self, service):
        meta = create(service, "My Prompt")
        assert meta.slug == "my-prompt" and meta.status == "active"
        assert service.resolve_prompt_id("my-prompt") == meta.prompt_id
        assert service.resolve_prompt_id(meta.prompt_id) == meta.prompt_id
        with pytest.raises(PromptNotFoundError):
            service.resolve_prompt_id("nope")

    def test_authored_slug_is_verbatim_and_unique(self, service):
        create(service, "A", slug="fixed")
        with pytest.raises(PromptSlugExistsError):
            create(service, "B", slug="fixed")

    def test_derived_slug_is_disambiguated(self, service):
        assert create(service, "Dup").slug == "dup"
        meta = create(service, "Dup!")
        assert meta.slug.startswith("dup") and meta.slug != "dup"

    def test_prompt_type_is_fixed_at_creation(self, service):
        meta = create(service, "Seg", content={}, prompt_type="segmentation")
        draft, _ = service.update_draft(
            meta.prompt_id,
            {
                "prompt_type": "standard",
                "definitions": [
                    {"id": "d", "fields": [{"name": "a", "type": "string", "description": "x"}]}
                ],
            },
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert draft.prompt_type == "segmentation"

    def test_derived_facets_follow_the_draft_until_publish(self, service):
        meta = create(service)
        assert [m.value for m in meta.derived.input_modalities] == ["text"]
        service.update_draft(
            meta.prompt_id,
            text_content("{{media p}}", variables=[{"name": "p", "type": "image"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert [m.value for m in service.get_prompt(meta.prompt_id).derived.input_modalities] == [
            "text",
            "image",
        ]
        assert service.events.of("PromptCreated")[0].prompt_type == "standard"


class TestPublish:
    def test_first_publish_is_1_0_0_with_latest_label(self, service):
        meta = create(service)
        v = service.publish_version(meta.prompt_id, TEST_USER_ID, release_notes="first")
        assert (v.version, v.bump, v.release_notes) == ("1.0.0", "major", "first")
        assert v.content_digest and v.signature_digest
        after = service.get_prompt(meta.prompt_id)
        assert after.labels == {"latest": "1.0.0"} and after.latest_by_major == {"1": "1.0.0"}
        event = service.events.of("PromptVersionPublished")[0]
        assert (event.version, event.bump, event.content_digest) == (
            "1.0.0",
            "major",
            v.content_digest,
        )

    def test_computed_bumps_patch_minor_major(self, service):
        meta = create(service)
        pid = meta.prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.update_draft(
            pid, text_content("Hello {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        assert service.publish_version(pid, TEST_USER_ID).version == "1.0.1"
        service.update_draft(
            pid,
            text_content(
                "Hello {{name}} {{extra}}",
                variables=[{"name": "name"}, {"name": "extra", "required": False}],
            ),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        assert service.publish_version(pid, TEST_USER_ID).version == "1.1.0"
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        preview = service.preview_publish(pid)
        assert preview["bump"] == "major" and preview["next_version"] == "2.0.0"
        assert any("type" in c["message"] for c in preview["changes"])
        v = service.publish_version(pid, TEST_USER_ID)
        assert v.version == "2.0.0"
        meta = service.get_prompt(pid)
        assert (
            meta.latest_by_major == {"1": "1.1.0", "2": "2.0.0"}
            and meta.labels["latest"] == "2.0.0"
        )

    def test_author_may_raise_but_not_lower_the_bump(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.update_draft(
            pid, text_content("Hello {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        assert service.publish_version(pid, TEST_USER_ID, bump="minor").version == "1.1.0"
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        with pytest.raises(InsufficientBumpError) as caught:
            service.publish_version(pid, TEST_USER_ID, bump="patch")
        assert caught.value.status_code == 422

    def test_publish_moves_labels_in_the_same_call(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID, move_labels=["production"])
        assert service.list_labels(pid) == {"latest": "1.0.0", "production": "1.0.0"}
        assert service.events.of("PromptLabelMoved")[0].label == "production"

    def test_publish_refuses_invalid_draft(self, service):
        pid = create(service, content=text_content("{{undeclared}}")).prompt_id
        with pytest.raises(TemplateSyntaxError):
            service.publish_version(pid, TEST_USER_ID)

    def test_import_only_version_field(self, service):
        pid = create(service).prompt_id
        with pytest.raises(ImportOnlyFieldError):
            service.publish_version(pid, TEST_USER_ID, version="3.1.0")
        v = service.publish_version(
            pid,
            TEST_USER_ID,
            version="3.1.0",
            source_template_version="3.1.0",
            from_templates_destination=True,
        )
        assert v.version == "3.1.0" and v.source_template_version == "3.1.0"
        assert service.get_prompt(pid).source_template_version == "3.1.0"
        # A later template version must honour the computed bump.
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        with pytest.raises(InsufficientBumpError):
            service.publish_version(
                pid, TEST_USER_ID, version="3.2.0", from_templates_destination=True
            )
        with pytest.raises(VersionImmutableError):
            service.publish_version(
                pid, TEST_USER_ID, version="3.0.0", from_templates_destination=True
            )
        assert (
            service.publish_version(
                pid, TEST_USER_ID, version="4.0.0", from_templates_destination=True
            ).version
            == "4.0.0"
        )

    def test_major_needs_a_person(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID, is_person=False)  # first version is fine
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        with pytest.raises(MajorPublishNeedsPersonError):
            service.publish_version(pid, "svc", is_person=False)
        assert service.publish_version(pid, TEST_USER_ID, is_person=True).version == "2.0.0"

    def test_json_output_resolves_the_block_at_publish_fail_closed(self, ddb_resource):
        service = make_service(ddb_resource, schema_gateway=None)
        pid = create(
            service,
            content=text_content(
                "{{name}}{{outputSchema}}",
                produces="json",
                output={"schema_ref": {"block_id": "b", "major": 1}},
            ),
        ).prompt_id
        with pytest.raises(OutputContractError):
            service.publish_version(pid, TEST_USER_ID)


class TestLabels:
    def test_set_and_delete_custom_label(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.set_label(pid, "production", "1.0.0", TEST_USER_ID)
        assert service.list_labels(pid)["production"] == "1.0.0"
        service.delete_label(pid, "production", TEST_USER_ID)
        assert "production" not in service.list_labels(pid)
        with pytest.raises(LabelNotFoundError):
            service.delete_label(pid, "production", TEST_USER_ID)

    def test_latest_is_read_only(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        with pytest.raises(LabelReadOnlyError):
            service.set_label(pid, "latest", "1.0.0", TEST_USER_ID)
        with pytest.raises(LabelReadOnlyError):
            service.delete_label(pid, "latest", TEST_USER_ID)
        with pytest.raises(LabelReadOnlyError):
            service.publish_version(pid, TEST_USER_ID, move_labels=["latest"])

    def test_label_must_point_at_a_version(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        with pytest.raises(VersionNotFoundError):
            service.set_label(pid, "production", "9.9.9", TEST_USER_ID)

    def test_ten_custom_labels(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        for i in range(MAX_LABELS):
            service.set_label(pid, f"l{i}", "1.0.0", TEST_USER_ID)
        with pytest.raises(LimitExceededError):
            service.set_label(pid, "one-more", "1.0.0", TEST_USER_ID)

    def test_label_in_use_blocks_delete_and_move_needs_confirm(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.update_draft(
            pid, text_content("Hello {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        service.publish_version(pid, TEST_USER_ID)
        service.set_label(pid, "production", "1.0.1", TEST_USER_ID)
        bind(service, pid, label="production")
        with pytest.raises(LabelInUseError) as caught:
            service.delete_label(pid, "production", TEST_USER_ID)
        assert caught.value.bindings == ["p1#n1"]
        with pytest.raises(LabelMoveNeedsConfirmationError):
            service.set_label(pid, "production", "1.0.0", TEST_USER_ID)
        service.set_label(pid, "production", "1.0.0", TEST_USER_ID, confirm=True)
        assert service.list_labels(pid)["production"] == "1.0.0"


class TestResolution:
    @pytest.fixture
    def published(self, service):
        pid = create(service).prompt_id
        for body in ("a {{name}}", "b {{name}}", "c {{name}}"):
            service.update_draft(pid, text_content(body), TEST_USER_ID, expected_updated_at=None)
            service.publish_version(pid, TEST_USER_ID)  # 1.0.0, 1.0.1, 1.0.2
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        service.publish_version(pid, TEST_USER_ID, move_labels=["staging"])  # 2.0.0
        service.set_label(pid, "production", "1.0.1", TEST_USER_ID)
        return pid

    def test_order_version_label_range_default(self, service, published):
        meta = service.get_prompt(published)
        assert service.resolve_version(meta, version="1.0.0") == "1.0.0"
        assert service.resolve_version(meta, label="production") == "1.0.1"
        assert service.resolve_version(meta, range_="^1") == "1.0.2"
        assert service.resolve_version(meta, range_="^2") == "2.0.0"
        assert service.resolve_version(meta) == "2.0.0"
        assert service.resolve_version(meta, label="latest") == "2.0.0"

    def test_unknown_references(self, service, published):
        meta = service.get_prompt(published)
        with pytest.raises(VersionNotFoundError):
            service.resolve_version(meta, version="1.9.0")
        with pytest.raises(LabelNotFoundError):
            service.resolve_version(meta, label="nope")
        with pytest.raises(NoMatchingVersionError):
            service.resolve_version(meta, range_="^5")

    def test_unpublished_prompt_has_nothing_to_resolve(self, service):
        meta = create(service)
        with pytest.raises(NoMatchingVersionError):
            service.resolve_version(meta)

    def test_compile_uses_the_resolved_version(self, service, published):
        result = service.compile(published, values={"name": "x"}, range_="^1")
        assert result.version == "1.0.2" and result.range == "^1"
        assert result.ir.messages[0].parts[0].text == "c "
        assert service.events.of("PromptCompiled")[-1].version == "1.0.2"
        assert service.compile(published, values={"name": 3}).version == "2.0.0"

    def test_compile_draft_and_inline(self, service):
        pid = create(service).prompt_id
        result = service.compile_draft(pid, {"name": "d"})
        assert result.draft and result.version is None and result.content_digest
        inline = service.compile_inline(text_content("Inline {{name}}"), {"name": "q"})
        assert inline.ir.messages[0].parts[-1].text == "q" and inline.prompt_id == ""
        with pytest.raises(OutputContractError, match="Only standard"):
            service.compile_inline(
                {
                    "prompt_type": "segmentation",
                    "definitions": [
                        {"id": "d", "fields": [{"name": "a", "type": "string", "description": "x"}]}
                    ],
                },
                {},
            )

    def test_compile_result_carries_settings_output_and_needs(self, service):
        pid = create(
            service,
            content=text_content(
                "{{name}}{{outputSchema}}",
                produces="json",
                output={"schema_ref": {"block_id": "b", "major": 1}},
                recommended={"model": {"alias": "default-text"}, "settings": {"temperature": 0.2}},
            ),
        ).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        result = service.compile(pid, values={"name": "x"})
        assert result.output is not None and result.output.resolved_schema["required"] == [
            "shot_list",
            "max_tokens",
        ]
        assert (
            result.settings.temperature == 0.2 and result.recommended_model.alias == "default-text"
        )
        assert result.needs.json_output and result.produces == "json"
        assert "shot_list" in result.ir.messages[0].parts[-1].text


class TestBindings:
    def test_validate_reports_unknown_and_missing(self, service):
        pid = create(
            service,
            content=text_content(
                "{{name}} {{#if x}}{{x}}{{/if}}",
                variables=[{"name": "name"}, {"name": "x", "required": False}],
            ),
        ).prompt_id
        result = service.validate_bindings(pid, variable_names=["nope"])
        assert result.resolved_against == "draft"
        assert result.unknown_variables == ["nope"] and result.missing_required_variables == [
            "name"
        ]
        assert not result.valid

    def test_binding_row_is_written_synchronously_and_read_by_archive(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        result = bind(service, pid, range_="^1")
        assert result.valid and result.version == "1.0.0" and result.update_available is False
        rows = service.list_bindings(pid)
        assert [(b.pipeline_id, b.node_id, b.range, b.pipeline_name) for b in rows] == [
            ("p1", "n1", "^1", "Pipe p1")
        ]
        with pytest.raises(PromptReferencedError, match="Pipe p1"):
            service.archive_prompt(pid, TEST_USER_ID)
        assert service.remove_pipeline_bindings(pid, "p1") == 1
        assert service.archive_prompt(pid, TEST_USER_ID).archived

    def test_update_available_for_a_range_behind_the_newest_major(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.update_draft(
            pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        service.publish_version(pid, TEST_USER_ID)
        assert bind(service, pid, range_="^1").update_available is True
        preview_pid = create(service, "Other").prompt_id
        service.publish_version(preview_pid, TEST_USER_ID)
        bind(service, preview_pid, range_="^1")
        service.update_draft(
            preview_pid,
            text_content("{{name}}", variables=[{"name": "name", "type": "number"}]),
            TEST_USER_ID,
            expected_updated_at=None,
        )
        preview = service.preview_publish(preview_pid)
        assert [b["pipeline_id"] for b in preview["bindings_on_older_majors"]] == ["p1"]

    def test_unknown_label_in_binding(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        with pytest.raises(LabelNotFoundError):
            service.validate_bindings(pid, variable_names=["name"], label="nope")


class TestArchive:
    def test_archived_prompt_refuses_writes_and_compile(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        meta = service.archive_prompt(pid, TEST_USER_ID)
        assert meta.archived and meta.scheduled_purge_at
        with pytest.raises(PromptArchivedError):
            service.update_draft(pid, text_content(), TEST_USER_ID, expected_updated_at=None)
        with pytest.raises(PromptArchivedError):
            service.publish_version(pid, TEST_USER_ID)
        with pytest.raises(PromptArchivedError):
            service.compile(pid, values={"name": "x"})
        with pytest.raises(PromptArchivedError):
            service.validate_bindings(pid, variable_names=[])
        assert service.events.of("PromptArchived")

    def test_restore(self, service):
        pid = create(service).prompt_id
        service.archive_prompt(pid, TEST_USER_ID)
        restored = service.restore_prompt(pid, TEST_USER_ID)
        assert not restored.archived and restored.scheduled_purge_at is None
        assert service.events.of("PromptRestored")

    def test_list_filters(self, service):
        a = create(
            service,
            "Alpha",
            content=text_content(
                "{{media p}}", variables=[{"name": "p", "type": "image"}], produces="image"
            ),
        )
        create(service, "Beta")
        service.archive_prompt(a.prompt_id, TEST_USER_ID)
        names = lambda **f: [p.name for p in service.list_prompts(filters=f)[0]]  # noqa: E731
        assert names() == ["Beta"]
        assert names(archived=True) == ["Alpha"]
        assert names(include_archived=True, works_with="image") == ["Alpha"]
        assert names(include_archived=True, prompt_type="standard", q="alp") == ["Alpha"]


class TestDuplicateAndMetadata:
    def test_duplicate_copies_a_version_or_the_draft(self, service):
        pid = create(service).prompt_id
        service.publish_version(pid, TEST_USER_ID)
        service.update_draft(
            pid, text_content("draft {{name}}"), TEST_USER_ID, expected_updated_at=None
        )
        copy = service.duplicate_prompt(pid, TEST_USER_ID, new_name="Copy")
        assert service.get_draft(copy.prompt_id).body == "Hi {{name}}"
        unpublished = create(service, "Unpub", content=text_content("only draft"))
        copy2 = service.duplicate_prompt(unpublished.prompt_id, TEST_USER_ID, new_name="Copy2")
        assert service.get_draft(copy2.prompt_id).body == "only draft"

    def test_rename_moves_the_slug_only_before_first_publish(self, service):
        pid = create(service, "First").prompt_id
        service.update_metadata(pid, {"name": "Second"}, TEST_USER_ID)
        assert service.get_prompt(pid).slug == "second"
        service.publish_version(pid, TEST_USER_ID)
        service.update_metadata(pid, {"name": "Third"}, TEST_USER_ID)
        assert service.get_prompt(pid).slug == "second"
        assert [r["name"] for r in service.name_history(pid)] == ["First", "Second", "Third"]
