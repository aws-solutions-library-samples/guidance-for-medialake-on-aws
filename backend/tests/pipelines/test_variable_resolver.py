"""Unit tests for the pipeline variable resolver."""

from __future__ import annotations

import pytest
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineConfiguration,
    PipelineSettings,
    VariableDefinition,
    VariablesConfig,
    VariableType,
    VariableValidations,
)
from domain.variable_resolver import (
    NAMESPACES,
    ResolutionContext,
    VariableResolutionError,
    VariableResolver,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _node(
    instance_id: str,
    alias: str = "",
    category: NodeCategory = NodeCategory.MEDIA_PROCESSING,
    configuration: dict | None = None,
) -> NodeConfig:
    return NodeConfig(
        instance_id=instance_id,
        node_type=f"test-{category.value}",
        alias=alias or instance_id,
        category=category,
        execution_pattern=ExecutionPattern.LAMBDA,
        configuration=configuration or {},
    )


def _edge(
    source: str,
    target: str,
    is_primary: bool = False,
    edge_id: str = "",
) -> EdgeConfig:
    return EdgeConfig(
        id=edge_id or f"e_{source}_{target}",
        source=source,
        source_handle="output",
        target=target,
        target_handle="input",
        data_type="any",
        is_primary=is_primary,
    )


def _context(**overrides) -> ResolutionContext:
    """Create a ResolutionContext with sensible defaults."""
    defaults = {
        "current_node_id": "n_target",
        "edges": [],
        "nodes": [],
        "node_outputs": {},
        "environment_slug": "dev",
        "variable_definitions": [],
        "runtime_overrides": {},
        "pipeline_env_overrides": {},
        "workspace_env_overrides": {},
        "params": {},
        "ctx": {},
        "env_metadata": {"slug": "dev"},
        "assets": {},
    }
    defaults.update(overrides)
    return ResolutionContext(**defaults)


@pytest.fixture
def resolver() -> VariableResolver:
    return VariableResolver()


# ---------------------------------------------------------------------------
# Namespace support
# ---------------------------------------------------------------------------


class TestNamespaces:
    """8 namespaces supported."""

    def test_all_eight_namespaces_defined(self):
        assert len(NAMESPACES) == 8
        expected = {"nodes", "prev", "vars", "env", "params", "ctx", "assets", "prompts"}
        assert set(NAMESPACES) == expected

    def test_resolver_class_exposes_namespaces(self):
        assert VariableResolver.NAMESPACES == NAMESPACES


# ---------------------------------------------------------------------------
# ctx namespace
# ---------------------------------------------------------------------------


class TestCtxNamespace:
    def test_resolve_ctx_value(self, resolver: VariableResolver):
        ctx = _context(ctx={"execution_id": "exec-123", "tenant_id": "t-abc"})
        result = resolver.resolve_variable("ctx.execution_id", ctx)
        assert result == "exec-123"

    def test_resolve_ctx_nested(self, resolver: VariableResolver):
        ctx = _context(ctx={"meta": {"region": "us-east-1"}})
        result = resolver.resolve_variable("ctx.meta.region", ctx)
        assert result == "us-east-1"

    def test_ctx_undefined_key_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(ctx={"execution_id": "exec-123"})
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("ctx.missing_key", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# env namespace
# ---------------------------------------------------------------------------


class TestEnvNamespace:
    def test_resolve_env_slug(self, resolver: VariableResolver):
        ctx = _context(env_metadata={"slug": "production", "region": "eu-west-1"})
        result = resolver.resolve_variable("env.slug", ctx)
        assert result == "production"

    def test_env_undefined_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(env_metadata={"slug": "dev"})
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("env.missing", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# vars namespace — 4-layer hierarchy
# ---------------------------------------------------------------------------


class TestVarsNamespace:
    def test_runtime_override_highest_priority(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"api_key": "runtime-key"},
            pipeline_env_overrides={"api_key": "pipeline-key"},
            workspace_env_overrides={"api_key": "workspace-key"},
            variable_definitions=[
                VariableDefinition(name="api_key", type=VariableType.STRING, default="default-key")
            ],
        )
        result = resolver.resolve_variable("vars.api_key", ctx)
        assert result == "runtime-key"

    def test_pipeline_env_override_second_priority(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={},
            pipeline_env_overrides={"api_key": "pipeline-key"},
            workspace_env_overrides={"api_key": "workspace-key"},
            variable_definitions=[
                VariableDefinition(name="api_key", type=VariableType.STRING, default="default-key")
            ],
        )
        result = resolver.resolve_variable("vars.api_key", ctx)
        assert result == "pipeline-key"

    def test_workspace_env_override_third_priority(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={},
            pipeline_env_overrides={},
            workspace_env_overrides={"api_key": "workspace-key"},
            variable_definitions=[
                VariableDefinition(name="api_key", type=VariableType.STRING, default="default-key")
            ],
        )
        result = resolver.resolve_variable("vars.api_key", ctx)
        assert result == "workspace-key"

    def test_default_value_lowest_priority(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={},
            pipeline_env_overrides={},
            workspace_env_overrides={},
            variable_definitions=[
                VariableDefinition(name="api_key", type=VariableType.STRING, default="default-key")
            ],
        )
        result = resolver.resolve_variable("vars.api_key", ctx)
        assert result == "default-key"

    def test_undefined_variable_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(variable_definitions=[])
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.nonexistent", ctx)
        assert exc_info.value.code == "VAR_001"

    def test_no_default_and_no_overrides_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(
            variable_definitions=[
                VariableDefinition(name="api_key", type=VariableType.STRING, default=None)
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.api_key", ctx)
        assert exc_info.value.code == "VAR_001"

    def test_vars_no_name_raises_var_001(self, resolver: VariableResolver):
        ctx = _context()
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# params namespace
# ---------------------------------------------------------------------------


class TestParamsNamespace:
    def test_resolve_param(self, resolver: VariableResolver):
        ctx = _context(params={"timeout": 300, "retries": 3})
        result = resolver.resolve_variable("params.timeout", ctx)
        assert result == 300

    def test_nested_param(self, resolver: VariableResolver):
        ctx = _context(params={"config": {"batch_size": 50}})
        result = resolver.resolve_variable("params.config.batch_size", ctx)
        assert result == 50

    def test_undefined_param_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(params={})
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("params.missing", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# nodes namespace
# ---------------------------------------------------------------------------


class TestNodesNamespace:
    def test_resolve_node_output(self, resolver: VariableResolver):
        ctx = _context(
            node_outputs={"transcoder": {"output": {"url": "s3://bucket/out.mp4"}}},
        )
        result = resolver.resolve_variable("nodes.transcoder.output.url", ctx)
        assert result == "s3://bucket/out.mp4"

    def test_node_output_entire_dict(self, resolver: VariableResolver):
        output = {"url": "s3://bucket/out.mp4", "format": "mp4"}
        ctx = _context(node_outputs={"transcoder": {"output": output}})
        result = resolver.resolve_variable("nodes.transcoder.output", ctx)
        assert result == output

    def test_undefined_node_alias_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(node_outputs={})
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("nodes.missing_node.output", ctx)
        assert exc_info.value.code == "VAR_001"

    def test_nodes_no_alias_raises_var_001(self, resolver: VariableResolver):
        ctx = _context()
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("nodes", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# prev namespace — retired; refused like the middlewares refuse it
# ---------------------------------------------------------------------------


class TestPrevNamespaceIsRefused:
    """``prev`` named an upstream by edge order. Both middlewares refuse it at
    runtime, so design-time resolution must refuse it too rather than tell an
    author it works."""

    @pytest.mark.parametrize("inbound", [0, 1, 2])
    def test_prev_is_refused_whatever_the_topology(self, resolver: VariableResolver, inbound: int):
        nodes = [_node(f"n_{i}", alias=f"node_{i}") for i in range(inbound)]
        target = _node("n_target", alias="target")
        ctx = _context(
            current_node_id="n_target",
            edges=[_edge(n.instance_id, "n_target") for n in nodes],
            nodes=[*nodes, target],
            node_outputs={n.alias: {"result": "x"} for n in nodes},
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("prev.result", ctx)
        assert exc_info.value.code == "VAR_003"
        assert "{{nodes.<alias>.output.<path>}}" in exc_info.value.message


# ---------------------------------------------------------------------------
# assets namespace (placeholder) and the retired prompts namespace
# ---------------------------------------------------------------------------


class TestPlaceholderNamespaces:
    def test_assets_resolve_from_context(self, resolver: VariableResolver):
        ctx = _context(assets={"image_001": {"url": "s3://bucket/img.jpg"}})
        result = resolver.resolve_variable("assets.image_001.url", ctx)
        assert result == "s3://bucket/img.jpg"

    def test_assets_undefined_raises_var_001(self, resolver: VariableResolver):
        ctx = _context(assets={})
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("assets.missing", ctx)
        assert exc_info.value.code == "VAR_001"


class TestRetiredPromptsNamespace:
    """A v2 compiled prompt is an IR, so it can never be interpolated.

    The namespace previously resolved against an always-empty dict, which meant a
    v1-style reference either raised a bare "key not found" or, for a bare
    ``{{prompts}}``, substituted ``{}`` into the config. Both hid the fact that
    the mechanism no longer exists.
    """

    @pytest.mark.parametrize(
        "reference",
        [
            "prompts",
            "prompts.summarize",
            "prompts.summarize.compiled",
            "prompts.landscape_generator.compiled",
        ],
    )
    def test_any_prompts_reference_raises_var_006(self, resolver: VariableResolver, reference: str):
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable(reference, _context())
        assert exc_info.value.code == "VAR_006"

    def test_error_points_at_the_v2_replacement(self, resolver: VariableResolver):
        """The message must name the mechanism that replaced it, not just fail."""
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("prompts.summarize.compiled", _context())
        message = exc_info.value.message
        assert "slots" in message
        assert "promptId" in message

    def test_prompts_stays_a_known_namespace(self):
        """Kept in NAMESPACES so the failure is VAR_006, not a generic VAR_005."""
        assert "prompts" in NAMESPACES


# ---------------------------------------------------------------------------
# Invalid namespace (VAR_005)
# ---------------------------------------------------------------------------


class TestInvalidNamespace:
    def test_invalid_namespace_raises_var_005(self, resolver: VariableResolver):
        ctx = _context()
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("invalid.something", ctx)
        assert exc_info.value.code == "VAR_005"

    def test_empty_reference_raises_var_001(self, resolver: VariableResolver):
        ctx = _context()
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("", ctx)
        assert exc_info.value.code == "VAR_001"


# ---------------------------------------------------------------------------
# Circular reference detection (VAR_004)
# ---------------------------------------------------------------------------


class TestCircularReference:
    def test_circular_reference_raises_var_004(self, resolver: VariableResolver):
        ctx = _context()
        ctx._resolving.add("ctx.value")
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("ctx.value", ctx)
        assert exc_info.value.code == "VAR_004"


# ---------------------------------------------------------------------------
# Escaping
# ---------------------------------------------------------------------------


class TestEscaping:
    def test_escaped_braces_produce_literal(self, resolver: VariableResolver):
        ctx = _context()
        result = resolver.resolve_string("prefix \\{{literal}} suffix", ctx)
        assert result == "prefix {{literal}} suffix"

    def test_mixed_escaped_and_real_references(self, resolver: VariableResolver):
        ctx = _context(ctx={"name": "test"})
        result = resolver.resolve_string("Hello {{ctx.name}}, use \\{{var}} for templates", ctx)
        assert result == "Hello test, use {{var}} for templates"

    def test_no_references_returns_unchanged(self, resolver: VariableResolver):
        ctx = _context()
        result = resolver.resolve_string("plain text", ctx)
        assert result == "plain text"

    def test_only_escaped_returns_literal(self, resolver: VariableResolver):
        ctx = _context()
        result = resolver.resolve_string("\\{{not_a_var}}", ctx)
        assert result == "{{not_a_var}}"


# ---------------------------------------------------------------------------
# String template resolution
# ---------------------------------------------------------------------------


class TestStringResolution:
    def test_single_reference_in_string(self, resolver: VariableResolver):
        ctx = _context(ctx={"name": "pipeline-1"})
        result = resolver.resolve_string("Pipeline: {{ctx.name}}", ctx)
        assert result == "Pipeline: pipeline-1"

    def test_multiple_references_in_string(self, resolver: VariableResolver):
        ctx = _context(
            ctx={"name": "pipeline-1"},
            env_metadata={"slug": "prod"},
        )
        result = resolver.resolve_string("{{ctx.name}} in {{env.slug}}", ctx)
        assert result == "pipeline-1 in prod"

    def test_full_string_reference_returns_typed_value(self, resolver: VariableResolver):
        """When the entire string is a single reference, return the typed value."""
        ctx = _context(ctx={"count": 42})
        result = resolver.resolve_value("{{ctx.count}}", ctx)
        assert result == 42
        assert isinstance(result, int)

    def test_embedded_reference_returns_string(self, resolver: VariableResolver):
        """When reference is embedded in text, result is always a string."""
        ctx = _context(ctx={"count": 42})
        result = resolver.resolve_value("Count: {{ctx.count}}", ctx)
        assert result == "Count: 42"
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# resolve_value — recursive resolution
# ---------------------------------------------------------------------------


class TestResolveValue:
    def test_resolve_dict(self, resolver: VariableResolver):
        ctx = _context(ctx={"name": "test"})
        result = resolver.resolve_value({"key": "{{ctx.name}}", "static": "hello"}, ctx)
        assert result == {"key": "test", "static": "hello"}

    def test_resolve_list(self, resolver: VariableResolver):
        ctx = _context(ctx={"a": "x", "b": "y"})
        result = resolver.resolve_value(["{{ctx.a}}", "{{ctx.b}}"], ctx)
        assert result == ["x", "y"]

    def test_resolve_non_string_passthrough(self, resolver: VariableResolver):
        ctx = _context()
        assert resolver.resolve_value(42, ctx) == 42
        assert resolver.resolve_value(True, ctx) is True
        assert resolver.resolve_value(None, ctx) is None


# ---------------------------------------------------------------------------
# resolve_all — full pipeline resolution
# ---------------------------------------------------------------------------


class TestResolveAll:
    def test_resolve_all_basic(self, resolver: VariableResolver):
        node = _node("n1", alias="step1", configuration={"url": "{{ctx.base_url}}/api"})
        config = PipelineConfiguration(
            nodes=[node],
            edges=[],
            settings=PipelineSettings(),
        )
        result = resolver.resolve_all(
            configuration=config,
            environment_slug="dev",
            execution_context={"base_url": "https://dev.example.com"},
        )
        assert result.is_valid
        assert result.resolved_nodes["n1"]["url"] == "https://dev.example.com/api"

    def test_resolve_all_with_vars(self, resolver: VariableResolver):
        node = _node("n1", alias="step1", configuration={"key": "{{vars.api_key}}"})
        config = PipelineConfiguration(
            nodes=[node],
            edges=[],
            settings=PipelineSettings(),
            variables=VariablesConfig(
                definitions=[
                    VariableDefinition(
                        name="api_key", type=VariableType.STRING, default="default-key"
                    )
                ],
                environments={"prod": {"api_key": "prod-key"}},
            ),
        )
        # dev environment — no override, falls to default
        result = resolver.resolve_all(
            configuration=config,
            environment_slug="dev",
        )
        assert result.is_valid
        assert result.resolved_nodes["n1"]["key"] == "default-key"

        # prod environment — pipeline-level override
        result = resolver.resolve_all(
            configuration=config,
            environment_slug="prod",
        )
        assert result.is_valid
        assert result.resolved_nodes["n1"]["key"] == "prod-key"

    def test_resolve_all_collects_errors(self, resolver: VariableResolver):
        node = _node("n1", alias="step1", configuration={"key": "{{invalid.ref}}"})
        config = PipelineConfiguration(
            nodes=[node],
            edges=[],
            settings=PipelineSettings(),
        )
        result = resolver.resolve_all(
            configuration=config,
            environment_slug="dev",
        )
        assert not result.is_valid
        assert any(e.code == "VAR_005" for e in result.errors)

    def test_resolve_all_runtime_overrides(self, resolver: VariableResolver):
        node = _node("n1", alias="step1", configuration={"key": "{{vars.api_key}}"})
        config = PipelineConfiguration(
            nodes=[node],
            edges=[],
            settings=PipelineSettings(),
            variables=VariablesConfig(
                definitions=[
                    VariableDefinition(name="api_key", type=VariableType.STRING, default="default")
                ],
            ),
        )
        result = resolver.resolve_all(
            configuration=config,
            environment_slug="dev",
            runtime_overrides={"api_key": "override-key"},
        )
        assert result.is_valid
        assert result.resolved_nodes["n1"]["key"] == "override-key"


# ---------------------------------------------------------------------------
# validate_references — syntax-only validation
# ---------------------------------------------------------------------------


class TestValidateReferences:
    def test_valid_references(self, resolver: VariableResolver):
        config = PipelineConfiguration(
            nodes=[
                _node("n1", configuration={"url": "{{ctx.base_url}}", "key": "{{vars.api_key}}"}),
            ],
            edges=[],
        )
        errors = resolver.validate_references(config)
        assert len(errors) == 0

    def test_invalid_namespace_detected(self, resolver: VariableResolver):
        config = PipelineConfiguration(
            nodes=[
                _node("n1", configuration={"url": "{{badns.value}}"}),
            ],
            edges=[],
        )
        errors = resolver.validate_references(config)
        assert len(errors) == 1
        assert errors[0].code == "VAR_005"

    def test_nested_dict_references_validated(self, resolver: VariableResolver):
        config = PipelineConfiguration(
            nodes=[
                _node("n1", configuration={"nested": {"url": "{{wrong.value}}"}}),
            ],
            edges=[],
        )
        errors = resolver.validate_references(config)
        assert len(errors) == 1
        assert errors[0].code == "VAR_005"

    def test_list_references_validated(self, resolver: VariableResolver):
        config = PipelineConfiguration(
            nodes=[
                _node("n1", configuration={"items": ["{{bad.ref}}"]}),
            ],
            edges=[],
        )
        errors = resolver.validate_references(config)
        assert len(errors) == 1
        assert errors[0].code == "VAR_005"

    def test_no_references_is_valid(self, resolver: VariableResolver):
        config = PipelineConfiguration(
            nodes=[
                _node("n1", configuration={"static": "hello", "count": 42}),
            ],
            edges=[],
        )
        errors = resolver.validate_references(config)
        assert len(errors) == 0


# ---------------------------------------------------------------------------
# Type coercion
# ---------------------------------------------------------------------------


class TestTypeCoercion:
    """Type coercion rules."""

    def test_number_to_string_safe(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 42},
            variable_definitions=[
                VariableDefinition(name="count", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == "42"

    def test_float_to_string_safe(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"rate": 3.14},
            variable_definitions=[
                VariableDefinition(name="rate", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.rate", ctx)
        assert result == "3.14"

    def test_boolean_to_string(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": True},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result == "true"

    def test_boolean_false_to_string(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": False},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result == "false"

    def test_string_to_number_int(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": "42"},
            variable_definitions=[
                VariableDefinition(name="count", type=VariableType.NUMBER, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 42
        assert isinstance(result, int)

    def test_string_to_number_float(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"rate": "3.14"},
            variable_definitions=[
                VariableDefinition(name="rate", type=VariableType.NUMBER, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.rate", ctx)
        assert result == 3.14
        assert isinstance(result, float)

    def test_string_to_number_invalid_raises_var_002(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": "not_a_number"},
            variable_definitions=[
                VariableDefinition(name="count", type=VariableType.NUMBER, default=None)
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.count", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_string_to_boolean_true(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": "true"},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.BOOLEAN, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result is True

    def test_string_to_boolean_false(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": "false"},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.BOOLEAN, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result is False

    def test_string_to_boolean_case_insensitive(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": "TRUE"},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.BOOLEAN, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result is True

    def test_string_to_boolean_invalid_raises_var_002(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"flag": "yes"},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.BOOLEAN, default=None)
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.flag", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_boolean_to_number_raises_var_002(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": True},
            variable_definitions=[
                VariableDefinition(name="count", type=VariableType.NUMBER, default=None)
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.count", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_number_passthrough(self, resolver: VariableResolver):
        """Number value with number type should pass through unchanged."""
        ctx = _context(
            runtime_overrides={"count": 42},
            variable_definitions=[
                VariableDefinition(name="count", type=VariableType.NUMBER, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 42

    def test_string_passthrough(self, resolver: VariableResolver):
        """String value with string type should pass through unchanged."""
        ctx = _context(
            runtime_overrides={"name": "hello"},
            variable_definitions=[
                VariableDefinition(name="name", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.name", ctx)
        assert result == "hello"

    def test_boolean_passthrough(self, resolver: VariableResolver):
        """Boolean value with boolean type should pass through unchanged."""
        ctx = _context(
            runtime_overrides={"flag": True},
            variable_definitions=[
                VariableDefinition(name="flag", type=VariableType.BOOLEAN, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.flag", ctx)
        assert result is True


# ---------------------------------------------------------------------------
# Constraint validation
# ---------------------------------------------------------------------------


class TestConstraintValidation:
    """Validation constraints."""

    def test_min_constraint_passes(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 10},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(min=5),
                )
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 10

    def test_min_constraint_fails(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 2},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(min=5),
                )
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.count", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_max_constraint_passes(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 50},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(max=100),
                )
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 50

    def test_max_constraint_fails(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 150},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(max=100),
                )
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.count", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_min_max_range(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"count": 50},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(min=1, max=100),
                )
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 50

    def test_enum_constraint_passes(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"env": "production"},
            variable_definitions=[
                VariableDefinition(
                    name="env",
                    type=VariableType.STRING,
                    default=None,
                    validations=VariableValidations(enum=["development", "staging", "production"]),
                )
            ],
        )
        result = resolver.resolve_variable("vars.env", ctx)
        assert result == "production"

    def test_enum_constraint_fails(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"env": "invalid"},
            variable_definitions=[
                VariableDefinition(
                    name="env",
                    type=VariableType.STRING,
                    default=None,
                    validations=VariableValidations(enum=["development", "staging", "production"]),
                )
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.env", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_pattern_constraint_passes(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"api_key": "key-abc123"},
            variable_definitions=[
                VariableDefinition(
                    name="api_key",
                    type=VariableType.STRING,
                    default=None,
                    validations=VariableValidations(pattern=r"key-[a-z0-9]+"),
                )
            ],
        )
        result = resolver.resolve_variable("vars.api_key", ctx)
        assert result == "key-abc123"

    def test_pattern_constraint_fails(self, resolver: VariableResolver):
        ctx = _context(
            runtime_overrides={"api_key": "invalid-KEY"},
            variable_definitions=[
                VariableDefinition(
                    name="api_key",
                    type=VariableType.STRING,
                    default=None,
                    validations=VariableValidations(pattern=r"key-[a-z0-9]+"),
                )
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.api_key", ctx)
        assert exc_info.value.code == "VAR_002"

    def test_no_validations_skips_constraints(self, resolver: VariableResolver):
        """Variables without validations should not be constrained."""
        ctx = _context(
            runtime_overrides={"name": "anything"},
            variable_definitions=[
                VariableDefinition(name="name", type=VariableType.STRING, default=None)
            ],
        )
        result = resolver.resolve_variable("vars.name", ctx)
        assert result == "anything"

    def test_coercion_then_constraint(self, resolver: VariableResolver):
        """String→number coercion should happen before min/max validation."""
        ctx = _context(
            runtime_overrides={"count": "50"},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(min=1, max=100),
                )
            ],
        )
        result = resolver.resolve_variable("vars.count", ctx)
        assert result == 50

    def test_coercion_then_constraint_fails(self, resolver: VariableResolver):
        """String→number coercion then min/max validation failure."""
        ctx = _context(
            runtime_overrides={"count": "200"},
            variable_definitions=[
                VariableDefinition(
                    name="count",
                    type=VariableType.NUMBER,
                    default=None,
                    validations=VariableValidations(max=100),
                )
            ],
        )
        with pytest.raises(VariableResolutionError) as exc_info:
            resolver.resolve_variable("vars.count", ctx)
        assert exc_info.value.code == "VAR_002"
