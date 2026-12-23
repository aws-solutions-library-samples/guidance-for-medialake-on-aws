"""A connector type's declared settings and capabilities (live-source-connector).

The declaration is the only place a connector type's settings are described: the
connectors service validates against it, the wizard renders from it, and nothing in the
shared service is written for one type.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from connectors.domain.declaration import (
    CAPABILITIES,
    ConfigInvalid,
    DeclarationError,
    declaration_of,
    merge_patch,
)

_REPO_ROOT = Path(__file__).resolve().parents[4]

_TEMPLATE = {
    "name": "example-connector",
    "parameters": [
        {
            "name": "integration",
            "type": "integration_reference",
            "label": "Store",
            "required": True,
        },
        {
            "name": "pollSeconds",
            "type": "number",
            "label": "Poll every",
            "integer": True,
            "min": 1,
            "max": 50,
            "default": 10,
        },
        {
            "name": "filter",
            "type": "group",
            "label": "Filter",
            "children": [
                {
                    "name": "mode",
                    "type": "select",
                    "label": "Mode",
                    "options": [
                        {"value": "include", "label": "Include"},
                        {"value": "exclude", "label": "Exclude"},
                    ],
                    "default": "include",
                },
                {"name": "patterns", "type": "array", "label": "Patterns", "items": "text"},
            ],
        },
    ],
    "source_parameters": [
        {
            "name": "windowSeconds",
            "type": "number",
            "label": "Window",
            "integer": True,
            "min": 10,
            "max": 600,
            "default": 60,
        }
    ],
    "capabilities": ["browse", "notify", "poll"],
}


class TestReadingADeclaration:
    def test_it_reads_both_parameter_lists_and_the_capabilities(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        assert declaration.declared
        assert [p.name for p in declaration.parameters] == ["integration", "pollSeconds", "filter"]
        assert [p.name for p in declaration.source_parameters] == ["windowSeconds"]
        assert declaration.capabilities == ("browse", "notify", "poll")
        assert declaration.supports("notify") and not declaration.supports("upload")

    def test_a_template_without_parameters_is_not_on_the_declared_model(self) -> None:
        """A published version from before the model, with its free-form capabilities
        block — reported as undeclared, never guessed at."""
        legacy = {"name": "s3-connector", "capabilities": {"events": ["ObjectCreated:*"]}}
        declaration = declaration_of(legacy, strict=True)
        assert not declaration.declared
        assert declaration.capabilities == ()

    def test_source_parameters_alone_are_refused(self) -> None:
        with pytest.raises(DeclarationError, match="need parameters"):
            declaration_of({"source_parameters": []}, strict=True)

    @pytest.mark.parametrize(
        ("change", "match"),
        [
            ({"capabilities": None}, "capabilities must be a list"),
            ({"capabilities": ["browse", "teleport"]}, "unknown capability 'teleport'"),
            ({"parameters": {"name": "x"}}, "parameters must be a list"),
            (
                {"parameters": [{"name": "x", "type": "select", "label": "X"}]},
                "needs options or options_source",
            ),
            (
                {
                    "parameters": [
                        {"name": "x", "type": "text", "label": "X"},
                        {"name": "x", "type": "text", "label": "Again"},
                    ]
                },
                "duplicate parameter name",
            ),
            (
                {"parameters": [{"name": "x", "type": "text", "label": "X", "colour": "red"}]},
                "colour",
            ),
        ],
    )
    def test_a_malformed_declaration_is_refused_when_authoring(self, change, match) -> None:
        with pytest.raises(DeclarationError, match=match):
            declaration_of({**_TEMPLATE, **change}, strict=True)

    def test_a_malformed_declaration_reads_as_undeclared(self) -> None:
        """Read paths stay up: a published template is immutable, so refusing it on
        read would refuse forever."""
        declaration = declaration_of({**_TEMPLATE, "capabilities": ["teleport"]})
        assert not declaration.declared

    def test_capabilities_are_closed(self) -> None:
        assert {
            "browse",
            "notify",
            "poll",
            "sources",
            "sync",
            "read_range",
            "upload",
            "create_derived_asset_sources",
            "publish_events",
            "source_preview",
            "cleanup",
            "stats",
            "setup",
        } == CAPABILITIES

    def test_creating_derived_asset_sources_is_a_declarable_capability(self) -> None:
        template = {
            **_TEMPLATE,
            "capabilities": ["poll", "sources", "create_derived_asset_sources"],
        }
        declaration = declaration_of(template, strict=True)
        assert declaration.supports("create_derived_asset_sources")
        assert "create_derived_asset_sources" in declaration.as_wire()["capabilities"]


class TestValidatingSettings:
    def test_defaults_are_applied(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        assert declaration.validate_config({"integration": "int-1"}) == {
            "integration": "int-1",
            "pollSeconds": 10,
            # An absent group is created from its children's defaults.
            "filter": {"mode": "include"},
        }

    def test_defaults_are_applied_inside_a_group_that_is_present(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        config = declaration.validate_config({"integration": "i", "filter": {"patterns": ["a/"]}})
        assert config["filter"] == {"mode": "include", "patterns": ["a/"]}

    def test_an_optional_group_with_nothing_to_fill_stays_absent(self) -> None:
        """Creating it would fail its own required children for a setting nobody set."""
        template = {
            "parameters": [
                {
                    "name": "tag",
                    "type": "group",
                    "label": "Tag",
                    "children": [
                        {"name": "key", "type": "text", "label": "Key", "required": True},
                        {"name": "value", "type": "text", "label": "Value", "required": True},
                    ],
                }
            ],
            "capabilities": [],
        }
        declaration = declaration_of(template, strict=True)
        assert declaration.validate_config({}) == {}
        with pytest.raises(ConfigInvalid) as caught:
            declaration.validate_config({"tag": {"key": "lang"}})
        assert [e["path"] for e in caught.value.errors] == ["tag"]

    def test_each_item_of_a_repeatable_group_gets_its_defaults(self) -> None:
        template = {
            "parameters": [
                {
                    "name": "rules",
                    "type": "group",
                    "label": "Rules",
                    "array": True,
                    "children": [
                        {"name": "every", "type": "number", "label": "Every", "integer": True},
                        {"name": "anchor", "type": "number", "label": "Anchor", "default": 0},
                    ],
                }
            ],
            "capabilities": [],
        }
        declaration = declaration_of(template, strict=True)
        assert declaration.validate_config({"rules": [{"every": 60}, {"every": 30}]}) == {
            "rules": [{"every": 60, "anchor": 0}, {"every": 30, "anchor": 0}]
        }

    def test_unknown_keys_are_refused_inside_groups_too(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        with pytest.raises(ConfigInvalid) as caught:
            declaration.validate_config({"integration": "i", "filter": {"colour": "red"}})
        assert [e["path"] for e in caught.value.errors] == ["filter"]
        assert "colour" in caught.value.errors[0]["message"]

    def test_free_form_values_stay_open(self) -> None:
        """Only the objects a group declares are closed; a keyvalue map is the user's."""
        template = {
            "parameters": [{"name": "tags", "type": "keyvalue", "label": "Tags"}],
            "capabilities": [],
        }
        declaration = declaration_of(template, strict=True)
        assert declaration.validate_config({"tags": {"any_key": "x"}}) == {"tags": {"any_key": "x"}}

    def test_null_means_not_set(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        config = declaration.validate_config(
            {"integration": "i", "pollSeconds": None, "filter": {"mode": None}}
        )
        assert config["pollSeconds"] == 10
        assert config["filter"] == {"mode": "include"}

    def test_a_nullable_parameter_keeps_its_null(self) -> None:
        template = {
            "parameters": [{"name": "note", "type": "text", "label": "Note", "nullable": True}],
            "capabilities": [],
        }
        assert declaration_of(template, strict=True).validate_config({"note": None}) == {
            "note": None
        }

    def test_every_problem_is_named_with_its_path(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        with pytest.raises(ConfigInvalid) as caught:
            declaration.validate_config(
                {"pollSeconds": 99, "filter": {"mode": "maybe"}, "colour": "red"}
            )
        paths = {e["path"] for e in caught.value.errors}
        assert paths == {"", "pollSeconds", "filter.mode"}
        messages = " ".join(e["message"] for e in caught.value.errors)
        assert "'integration' is a required property" in messages
        assert "colour" in messages

    def test_settings_must_be_an_object(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        with pytest.raises(ConfigInvalid, match="must be an object"):
            declaration.validate_config(["integration"])  # type: ignore[arg-type]

    def test_a_source_carries_its_own_settings(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        assert declaration.validate_source_config({}) == {"windowSeconds": 60}
        assert declaration.validate_source_config({"windowSeconds": 30}) == {"windowSeconds": 30}
        with pytest.raises(ConfigInvalid):
            declaration.validate_source_config({"windowSeconds": 5})


class TestImmutableSettings:
    def test_a_template_names_the_settings_fixed_at_create(self) -> None:
        declaration = declaration_of(
            {**_TEMPLATE, "immutable_parameters": ["integration"]}, strict=True
        )
        assert declaration.immutable_parameters == ("integration",)
        assert (
            declaration.changed_immutable(
                {"integration": "a", "pollSeconds": 10}, {"integration": "a", "pollSeconds": 20}
            )
            == []
        )
        assert declaration.changed_immutable({"integration": "a"}, {"integration": "b"}) == [
            "integration"
        ]

    @pytest.mark.parametrize(
        ("immutable", "match"),
        [
            ("integration", "must be a list"),
            (["missing"], "names no top-level parameter"),
            (["mode"], "names no top-level parameter"),  # a group child, not top level
        ],
    )
    def test_it_must_name_top_level_parameters(self, immutable, match) -> None:
        with pytest.raises(DeclarationError, match=match):
            declaration_of({**_TEMPLATE, "immutable_parameters": immutable}, strict=True)

    def test_it_needs_parameters(self) -> None:
        with pytest.raises(DeclarationError, match="need parameters"):
            declaration_of({"immutable_parameters": []}, strict=True)


class TestOptionSources:
    @staticmethod
    def _with(source: str, depends_on: str | None = "store") -> dict:
        picker = {
            "name": "item",
            "type": "select",
            "label": "Item",
            "options_source": source,
        }
        if depends_on:
            picker["depends_on"] = depends_on
        return {
            "parameters": [
                {"name": "store", "type": "text", "label": "Store"},
                {"name": "endpoint", "type": "text", "label": "Endpoint"},
                picker,
            ],
            "capabilities": [],
        }

    def test_a_source_reads_its_sibling_and_fills_another(self) -> None:
        declaration_of(
            self._with("api:/things?store={store}&fields=id,label&sets=endpoint:endpoint"),
            strict=True,
        )

    def test_a_placeholder_must_be_the_declared_dependency(self) -> None:
        with pytest.raises(DeclarationError, match="not its depends_on"):
            declaration_of(self._with("api:/things?store={endpoint}"), strict=True)

    def test_sets_must_name_a_sibling(self) -> None:
        with pytest.raises(DeclarationError, match="not a sibling"):
            declaration_of(self._with("api:/things?sets=region:region"), strict=True)


class TestMergePatch:
    def test_objects_merge_null_removes_and_lists_replace(self) -> None:
        stored = {"a": 1, "group": {"x": [1, 2], "y": "keep"}, "gone": True}
        patch = {"group": {"x": [3]}, "gone": None, "new": {"z": 1}}
        assert merge_patch(stored, patch) == {
            "a": 1,
            "group": {"x": [3], "y": "keep"},
            "new": {"z": 1},
        }
        assert stored["group"]["x"] == [1, 2]  # the stored config is not mutated

    def test_a_patch_followed_by_validation_restores_a_default(self) -> None:
        declaration = declaration_of(_TEMPLATE, strict=True)
        stored = declaration.validate_config({"integration": "i", "pollSeconds": 30})
        assert (
            declaration.validate_config(merge_patch(stored, {"pollSeconds": None}))["pollSeconds"]
            == 10
        )


class TestTheCatalogShape:
    def test_the_wizard_gets_parameters_capabilities_and_schemas(self) -> None:
        wire = declaration_of(_TEMPLATE, strict=True).as_wire()
        assert wire["declared"] is True
        assert wire["capabilities"] == ["browse", "notify", "poll"]
        assert wire["parameters"][1] == {
            "name": "pollSeconds",
            "type": "number",
            "label": "Poll every",
            "required": False,
            "integer": True,
            "min": 1.0,
            "max": 50.0,
            "default": 10,
        }
        assert wire["immutableParameters"] == []
        # What the service fills in, so a form starts from the server's defaults.
        assert wire["defaults"] == {"pollSeconds": 10, "filter": {"mode": "include"}}
        assert wire["sourceDefaults"] == {"windowSeconds": 60}
        assert wire["configSchema"]["additionalProperties"] is False
        assert wire["configSchema"]["properties"]["filter"]["additionalProperties"] is False
        assert wire["configSchema"]["required"] == ["integration"]
        assert wire["sourceConfigSchema"]["properties"]["windowSeconds"]["minimum"] == 10

    def test_the_wire_never_carries_a_copy_target(self) -> None:
        """``copy_target`` is removed from the platform: a template that still names one is
        read without it, and neither the wire nor the declaration has the block."""
        template = {
            **_TEMPLATE,
            "parameters": [
                *_TEMPLATE["parameters"],
                {"name": "toConnector", "type": "text", "label": "To", "required": True},
                {"name": "toPath", "type": "text", "label": "Path", "required": True},
            ],
            "immutable_parameters": ["toConnector", "toPath"],
            "copy_target": {"connector": "toConnector", "prefix": "toPath"},
        }
        declaration = declaration_of(template, strict=True)
        assert "copyTarget" not in declaration.as_wire()
        assert not hasattr(declaration, "copy_target")
        assert "copyTarget" not in declaration_of(_TEMPLATE, strict=True).as_wire()

    def test_an_undeclared_type_sends_no_schema(self) -> None:
        wire = declaration_of({"name": "old"}).as_wire()
        assert wire == {
            "declared": False,
            "parameters": [],
            "sourceParameters": [],
            "capabilities": [],
            "immutableParameters": [],
            "configSchema": None,
            "sourceConfigSchema": None,
            "defaults": {},
            "sourceDefaults": {},
        }


def _templates() -> list[Path]:
    return sorted((_REPO_ROOT / "extensions" / "connectors").glob("*/*/template.yaml"))


@pytest.mark.parametrize(
    "path", _templates(), ids=lambda p: f"{p.parent.parent.name}/{p.parent.name}"
)
def test_every_shipped_declaration_parses_strictly(path: Path) -> None:
    declaration_of(yaml.safe_load(path.read_text(encoding="utf-8")), strict=True)


_CHECKED = {
    **_TEMPLATE,
    "parameters": [
        *_TEMPLATE["parameters"],
        {"name": "writeTo", "type": "integration_reference", "label": "Write"},
        {"name": "writeOn", "type": "boolean", "label": "On", "default": False},
    ],
}

_CHECK = {
    "parameter": "writeTo",
    "purpose": "write",
    "required_when": {"field": "writeOn", "equals": True},
    "distinct_from": "integration",
    "same_endpoint_as": "integration",
}


class TestIntegrationChecks:
    def test_a_good_block_parses(self) -> None:
        declaration = declaration_of({**_CHECKED, "integration_checks": [_CHECK]}, strict=True)
        (check,) = declaration.integration_checks
        assert check.parameter == "writeTo"
        assert check.purpose == "write"
        assert check.required_when == ("writeOn", True)
        assert check.distinct_from == check.same_endpoint_as == "integration"
        assert check.error_code == "WRITE_INTEGRATION_INVALID"
        # The wizard's wire form does not change.
        assert "integrationChecks" not in declaration.as_wire()

    def test_one_parameter_may_carry_one_check_per_purpose(self) -> None:
        webhook = {
            **_CHECK,
            "purpose": "webhook",
            "required_when": {"field": "pollSeconds", "equals": 5},
        }
        declaration = declaration_of(
            {**_CHECKED, "integration_checks": [_CHECK, webhook]}, strict=True
        )
        write, hook = declaration.integration_checks
        assert (write.parameter, write.purpose) == ("writeTo", "write")
        assert (hook.parameter, hook.purpose) == ("writeTo", "webhook")
        # A webhook check is made on the write integration and answers with its code.
        assert hook.error_code == "WRITE_INTEGRATION_INVALID"

    def test_no_block_means_no_checks(self) -> None:
        assert declaration_of(_CHECKED, strict=True).integration_checks == ()

    @pytest.mark.parametrize(
        ("checks", "match"),
        [
            ({"parameter": "writeTo"}, "must be a list"),
            (["writeTo"], "must be an object"),
            ([{**_CHECK, "extra": 1}], "unknown keys"),
            ([{**_CHECK, "parameter": "pollSeconds"}], "integration_reference"),
            ([{**_CHECK, "parameter": "missing"}], "integration_reference"),
            ([{**_CHECK, "purpose": "admin"}], "purpose"),
            ([{**_CHECK, "distinct_from": "writeTo"}], "distinct_from"),
            ([{**_CHECK, "same_endpoint_as": "pollSeconds"}], "same_endpoint_as"),
            ([{**_CHECK, "required_when": {"field": "nope", "equals": True}}], "required_when"),
            ([{**_CHECK, "required_when": {"field": "writeOn"}}], "required_when"),
            ([_CHECK, _CHECK], "already has a check for purpose 'write'"),
        ],
    )
    def test_a_malformed_block_is_refused_when_authoring(self, checks, match) -> None:
        with pytest.raises(DeclarationError, match=match):
            declaration_of({**_CHECKED, "integration_checks": checks}, strict=True)

    def test_a_malformed_block_reads_as_undeclared(self) -> None:
        bad = {**_CHECKED, "integration_checks": [{**_CHECK, "purpose": "admin"}]}
        assert declaration_of(bad).declared is False

    def test_it_needs_parameters(self) -> None:
        with pytest.raises(DeclarationError, match="need parameters"):
            declaration_of({"integration_checks": []}, strict=True)


class TestPublishedEvents:
    """``published_events``: the detail types a worker may put on the platform bus."""

    @staticmethod
    def _template(**extra):
        return {
            "parameters": [],
            "capabilities": ["publish_events"],
            **extra,
        }

    def test_a_version_may_declare_its_events(self) -> None:
        declared = declaration_of(
            self._template(published_events=["TamsSourceIdle", "TamsFlowCreated"]), strict=True
        )
        assert declared.published_events == ("TamsSourceIdle", "TamsFlowCreated")

    def test_a_version_that_declares_none_has_none(self) -> None:
        assert declaration_of(self._template(), strict=True).published_events == ()

    @pytest.mark.parametrize(
        "bad",
        [
            [],
            "TamsSourceIdle",
            ["TamsSourceIdle", "TamsSourceIdle"],
            ["AssetCreated"],  # another domain's event
            ["NoSuchEvent"],
            [7],
        ],
    )
    def test_anything_else_is_refused(self, bad) -> None:
        with pytest.raises(DeclarationError):
            declaration_of(self._template(published_events=bad), strict=True)
        assert declaration_of(self._template(published_events=bad)).declared is False

    def test_it_needs_the_capability(self) -> None:
        with pytest.raises(DeclarationError, match="publish_events"):
            declaration_of(
                {"parameters": [], "capabilities": [], "published_events": ["TamsSourceIdle"]},
                strict=True,
            )

    def test_the_declared_list_is_what_the_role_gets(self) -> None:
        from connectors.domain.published_events import published_detail_types

        assert published_detail_types("tams", ("TamsSourceIdle",)) == ("TamsSourceIdle",)
        # No declaration: the type's table, as before the template carried the list.
        assert "TamsFlowSegmentsAdded" in published_detail_types("tams")
        assert published_detail_types("other") == ()
