"""Pipeline variable resolver — pure Python, no AWS imports.

Parses and resolves ``{{namespace.path.to.value}}`` Handlebars-style variable
references across 8 namespaces with a 9-step resolution sequence.

Namespaces:
    nodes   — any node output by alias
    prev    — retired; see :meth:`VariableResolver._resolve_prev`
    vars    — pipeline variables (4-layer hierarchy)
    env     — environment metadata
    params  — current node parameters
    ctx     — execution context metadata
    assets  — Asset Service references (placeholder)
    prompts — retired; see :meth:`VariableResolver._resolve_prompts`

Error codes:
    VAR_001 — Variable undefined (cannot be resolved at any layer)
    VAR_002 — Type mismatch (incompatible types, safe coercion not possible)
    VAR_003 — ``prev`` namespace used (retired: it named an upstream by edge order)
    VAR_004 — Circular reference detected
    VAR_005 — Invalid namespace (not one of the 8 supported)
    VAR_006 — ``prompts`` namespace used (retired under prompt-service v2)
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

from .models import (
    EdgeConfig,
    NodeConfig,
    PipelineConfiguration,
    VariableDefinition,
    VariableType,
)
from .validation import ValidationError

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

NAMESPACES: tuple[str, ...] = (
    "nodes",
    "prev",
    "vars",
    "env",
    "params",
    "ctx",
    "assets",
    "prompts",
)

#: Namespaces the NODE MIDDLEWARE resolves as a node starts, which this design-time
#: resolver does not: ``subject`` (the run's asset, for a node that declares
#: ``consumes.subject`` — medialake_node_core/subject_refs.py) and ``secrets``
#: (medialake_node_core/secrets.py). Listed so references to them are recognised
#: as valid wherever references are checked (the guide gate, G12).
MIDDLEWARE_NAMESPACES: tuple[str, ...] = ("subject", "secrets")

# Regex: match ``{{...}}`` but NOT ``\{{...}}``
_VAR_PATTERN = re.compile(r"(?<!\\)\{\{(.+?)\}\}")

# Regex: escaped literal ``\{{``
_ESCAPE_PATTERN = re.compile(r"\\(\{\{)")

# Max resolution depth to detect circular references
_MAX_RESOLUTION_DEPTH = 50


# ---------------------------------------------------------------------------
# Error types
# ---------------------------------------------------------------------------


class VariableResolutionError(Exception):
    """Raised when a variable reference cannot be resolved."""

    def __init__(self, code: str, message: str, reference: str = "") -> None:
        self.code = code
        self.message = message
        self.reference = reference
        super().__init__(f"[{code}] {message}")


# ---------------------------------------------------------------------------
# Context dataclasses
# ---------------------------------------------------------------------------


@dataclass
class ResolutionContext:
    """All context needed to resolve variable references for a single node."""

    # Node being resolved
    current_node_id: str = ""

    # Edge topology — needed for ``prev`` resolution
    edges: list[EdgeConfig] = field(default_factory=list)
    nodes: list[NodeConfig] = field(default_factory=list)

    # Upstream node outputs: alias → output dict
    node_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)

    # Environment
    environment_slug: str = ""

    # Pipeline variables config
    variable_definitions: list[VariableDefinition] = field(default_factory=list)

    # 4-layer variable values (highest to lowest priority)
    runtime_overrides: dict[str, Any] = field(default_factory=dict)
    pipeline_env_overrides: dict[str, Any] = field(default_factory=dict)
    workspace_env_overrides: dict[str, Any] = field(default_factory=dict)
    # defaults come from variable_definitions

    # Current node parameters
    params: dict[str, Any] = field(default_factory=dict)

    # Execution context metadata
    ctx: dict[str, Any] = field(default_factory=dict)

    # Environment metadata
    env_metadata: dict[str, Any] = field(default_factory=dict)

    # Placeholder store for external services. There is no ``prompts`` store:
    # the namespace is retired (VAR_006) and a compiled v2 prompt is an IR that
    # cannot be substituted into a configuration string.
    assets: dict[str, Any] = field(default_factory=dict)

    # Circular reference tracking
    _resolving: set[str] = field(default_factory=set)


@dataclass
class ResolvedConfiguration:
    """Result of resolving all variables in a pipeline configuration."""

    # Resolved node configurations: instance_id → resolved config dict
    resolved_nodes: dict[str, dict[str, Any]] = field(default_factory=dict)

    # Any errors encountered during resolution
    errors: list[ValidationError] = field(default_factory=list)

    # Step hashes (V1.1 stub): instance_id → hash string
    step_hashes: dict[str, str] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return len(self.errors) == 0


# ---------------------------------------------------------------------------
# Variable Resolver
# ---------------------------------------------------------------------------


class VariableResolver:
    """Resolves ``{{namespace.path}}`` references in pipeline configurations.

    Supports 8 namespaces and a 9-step resolution sequence.
    """

    NAMESPACES = NAMESPACES

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def resolve_all(
        self,
        configuration: PipelineConfiguration,
        environment_slug: str,
        runtime_overrides: dict[str, Any] | None = None,
        execution_context: dict[str, Any] | None = None,
        node_outputs: dict[str, dict[str, Any]] | None = None,
        env_metadata: dict[str, Any] | None = None,
        workspace_env_overrides: dict[str, Any] | None = None,
    ) -> ResolvedConfiguration:
        """Resolve all variable references across the entire pipeline.

        Follows the 9-step resolution sequence:
        1. ctx    — execution context metadata
        2. env    — active environment metadata
        3. vars   — walk 4-layer hierarchy
        4. params — node parameters after merge
        5. assets — Asset Service lookups (placeholder)
        6. prompts — retired (raises VAR_006); prompts are referenced from a
           node's own ``prompt`` config block, not interpolated
        7. prev   — refused (VAR_003)
        8. nodes  — read from upstream step state
        9. compute step hash (V1.1 stub)
        """
        result = ResolvedConfiguration()

        # Build pipeline-level env overrides
        pipeline_env = {}
        if configuration.variables and configuration.variables.environments:
            pipeline_env = configuration.variables.environments.get(environment_slug, {})

        var_defs = configuration.variables.definitions if configuration.variables else []

        for node in configuration.nodes:
            context = ResolutionContext(
                current_node_id=node.instance_id,
                edges=configuration.edges,
                nodes=configuration.nodes,
                node_outputs=node_outputs or {},
                environment_slug=environment_slug,
                variable_definitions=var_defs,
                runtime_overrides=runtime_overrides or {},
                pipeline_env_overrides=pipeline_env,
                workspace_env_overrides=workspace_env_overrides or {},
                params=dict(node.configuration),
                ctx=execution_context or {},
                env_metadata=env_metadata or {"slug": environment_slug},
                assets={},
            )

            try:
                resolved_config = self._resolve_dict(node.configuration, context)
                result.resolved_nodes[node.instance_id] = resolved_config
            except VariableResolutionError as exc:
                result.errors.append(ValidationError(code=exc.code, message=exc.message))

        return result

    def resolve_variable(self, reference: str, context: ResolutionContext) -> Any:
        """Resolve a single ``{{namespace.path.to.value}}`` reference.

        Args:
            reference: The inner content of ``{{ }}``, e.g. ``nodes.my_node.output.url``
            context: Resolution context with all available data.

        Returns:
            The resolved value.

        Raises:
            VariableResolutionError: If the reference cannot be resolved.
        """
        # Circular reference detection
        if reference in context._resolving:
            raise VariableResolutionError(
                code="VAR_004",
                message=f"Circular reference detected: {reference}",
                reference=reference,
            )

        if len(context._resolving) >= _MAX_RESOLUTION_DEPTH:
            raise VariableResolutionError(
                code="VAR_004",
                message=f"Maximum resolution depth exceeded for: {reference}",
                reference=reference,
            )

        context._resolving.add(reference)
        try:
            return self._do_resolve(reference, context)
        finally:
            context._resolving.discard(reference)

    def validate_references(self, configuration: PipelineConfiguration) -> list[ValidationError]:
        """Validate all variable references in a configuration without resolving.

        Checks that namespaces are valid and references are syntactically correct.
        """
        errors: list[ValidationError] = []
        for node in configuration.nodes:
            self._validate_dict_references(node.configuration, errors)
        return errors

    # ------------------------------------------------------------------
    # Internal resolution
    # ------------------------------------------------------------------

    def _do_resolve(self, reference: str, context: ResolutionContext) -> Any:
        """Core resolution logic — dispatches to namespace-specific handlers."""
        parts = reference.strip().split(".")
        if not parts or not parts[0]:
            raise VariableResolutionError(
                code="VAR_001",
                message="Empty variable reference",
                reference=reference,
            )

        namespace = parts[0]
        path = parts[1:]

        if namespace not in NAMESPACES:
            raise VariableResolutionError(
                code="VAR_005",
                message=f"Invalid namespace '{namespace}'. Must be one of: {', '.join(NAMESPACES)}",
                reference=reference,
            )

        # Dispatch to namespace handler
        handler = self._namespace_handlers.get(namespace)
        if handler is None:
            raise VariableResolutionError(
                code="VAR_005",
                message=f"No handler for namespace '{namespace}'",
                reference=reference,
            )

        return handler(self, path, context, reference)

    # ------------------------------------------------------------------
    # Namespace handlers
    # ------------------------------------------------------------------

    def _resolve_ctx(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``ctx.*`` — execution context metadata."""
        return self._walk_dict(context.ctx, path, reference)

    def _resolve_env(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``env.*`` — environment metadata (placeholder)."""
        return self._walk_dict(context.env_metadata, path, reference)

    def _resolve_vars(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``vars.*`` — pipeline variables with 4-layer hierarchy.

        Priority (highest to lowest):
        1. Runtime override
        2. Pipeline-level environment override
        3. Workspace-level environment override
        4. Variable definition default

        After resolution, applies type validation and coercion.
        """
        if not path:
            raise VariableResolutionError(
                code="VAR_001",
                message="Variable name required after 'vars' namespace",
                reference=reference,
            )

        var_name = path[0]
        remaining_path = path[1:]

        # Find the variable definition (needed for type validation)
        var_def: VariableDefinition | None = None
        for vd in context.variable_definitions:
            if vd.name == var_name:
                var_def = vd
                break

        value = None
        found = False

        # Layer 1: Runtime override
        if var_name in context.runtime_overrides:
            value = context.runtime_overrides[var_name]
            found = True

        # Layer 2: Pipeline-level environment override
        if not found and var_name in context.pipeline_env_overrides:
            value = context.pipeline_env_overrides[var_name]
            found = True

        # Layer 3: Workspace-level environment override
        if not found and var_name in context.workspace_env_overrides:
            value = context.workspace_env_overrides[var_name]
            found = True

        # Layer 4: Variable definition default
        if not found and var_def is not None and var_def.default is not None:
            value = var_def.default
            found = True

        if not found:
            raise VariableResolutionError(
                code="VAR_001",
                message=f"Variable '{var_name}' is undefined (not found in any resolution layer)",
                reference=reference,
            )

        # Apply type validation and coercion if we have a definition
        if var_def is not None and not remaining_path:
            value = self.validate_type(value, var_def)

        return self._walk_nested(value, remaining_path, reference)

    def _resolve_params(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``params.*`` — current node parameters."""
        return self._walk_dict(context.params, path, reference)

    def _resolve_assets(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``assets.*`` — Asset Service references (placeholder).

        Returns placeholder values for now; full implementation depends on
        Asset Service integration.
        """
        return self._walk_dict(context.assets, path, reference)

    def _resolve_prompts(
        self,
        path: list[str],
        context: ResolutionContext,  # noqa: ARG002 — namespace handler signature
        reference: str,
    ) -> Any:
        """Reject ``prompts.*`` — a v2 prompt cannot be interpolated into a string.

        Under the v2 prompt/model split the Prompt Service compiles a prompt into
        an *intermediate representation*: an ordered list of typed messages and
        parts (text, media refs, JSON schemas, entity anchors). The Models Service
        translates that IR into provider wire format. There is no "compiled
        string" to substitute into a node configuration value, so the namespace
        this handler serves has no meaning left.

        It stays registered rather than being deleted from :data:`NAMESPACES` so
        an author who copied a v1 reference gets *this* explanation instead of a
        bare VAR_005 "invalid namespace" — and, critically, instead of the old
        behaviour, which resolved against an always-empty dict and could only
        either raise a confusing key error or interpolate nothing at all.

        The v2 mechanism is the node's own ``prompt`` configuration block:
        ``{"prompt": {"promptId": ..., "alias": ...}, "slots": {...}}``. Slot
        values are ordinary config strings, so ``{{nodes.*}}`` and ``{{vars.*}}``
        still work *inside* them — that is where pipeline data enters a prompt.
        """
        requested = ".".join(["prompts", *path]) if path else "prompts"
        raise VariableResolutionError(
            code="VAR_006",
            message=(
                f"The 'prompts' namespace is not resolvable: '{requested}' cannot be "
                "interpolated because a compiled prompt is a structured intermediate "
                "representation, not a string. Reference the prompt from the node's "
                "'prompt' config block ({'promptId': ..., 'alias': ...}) and pass "
                "pipeline data through its 'slots' map instead."
            ),
            reference=reference,
        )

    def _resolve_prev(
        self,
        path: list[str],
        context: ResolutionContext,  # noqa: ARG002 — namespace handler signature
        reference: str,
    ) -> Any:
        """Reject ``prev.*`` — the node middleware refuses it at runtime.

        It meant "the primary inbound edge's source", so in a fan-in it named a
        different upstream depending on edge order, and inserting a node upstream
        silently repointed it. Both middlewares raise ``PrevReferenceError`` for it,
        so expanding it here told an author a reference worked that would then fail
        every run. Kept registered (like ``prompts``) so the author gets this
        message rather than a bare "invalid namespace".
        """
        requested = ".".join(["prev", *path]) if path else "prev"
        raise VariableResolutionError(
            code="VAR_003",
            message=(
                f"The 'prev' namespace is no longer supported ('{requested}'): it named an "
                "upstream by edge order, which changes when the graph changes. Reference the "
                "upstream node by its alias: {{nodes.<alias>.output.<path>}}."
            ),
            reference=reference,
        )

    def _resolve_nodes(
        self,
        path: list[str],
        context: ResolutionContext,
        reference: str,
    ) -> Any:
        """Resolve ``nodes.*`` — upstream node outputs by alias."""
        if not path:
            raise VariableResolutionError(
                code="VAR_001",
                message="Node alias required after 'nodes' namespace",
                reference=reference,
            )

        alias = path[0]
        remaining_path = path[1:]

        if alias not in context.node_outputs:
            raise VariableResolutionError(
                code="VAR_001",
                message=f"Node output for alias '{alias}' not available",
                reference=reference,
            )

        output = context.node_outputs[alias]
        return self._walk_nested(output, remaining_path, reference)

    # Handler dispatch table
    _namespace_handlers: dict[str, Any] = {
        "ctx": _resolve_ctx,
        "env": _resolve_env,
        "vars": _resolve_vars,
        "params": _resolve_params,
        "assets": _resolve_assets,
        "prompts": _resolve_prompts,
        "prev": _resolve_prev,
        "nodes": _resolve_nodes,
    }

    # ------------------------------------------------------------------
    # Type validation and coercion
    # ------------------------------------------------------------------

    def validate_type(self, value: Any, var_def: VariableDefinition) -> Any:
        """Validate and coerce a value to match the variable definition's type.

        Type coercion rules:
        - number→string: always safe (str(value))
        - boolean→string: "true"/"false"
        - string→number: parse float/int or raise VAR_002
        - string→boolean: "true"/"false" (case-insensitive) or raise VAR_002

        After coercion, validates constraints (min/max, enum, pattern).

        Returns:
            The coerced value.

        Raises:
            VariableResolutionError: VAR_002 if type mismatch or constraint violation.
        """
        coerced = self._coerce_value(value, var_def.type, var_def.name)
        if var_def.validations:
            self._validate_constraints(coerced, var_def)
        return coerced

    def _coerce_value(
        self,
        value: Any,
        target_type: VariableType,
        var_name: str,
    ) -> Any:
        """Coerce a value to the target type.

        Returns the coerced value or raises VAR_002.
        """
        if value is None:
            return value

        if target_type == VariableType.STRING:
            return self._coerce_to_string(value)
        elif target_type == VariableType.NUMBER:
            return self._coerce_to_number(value, var_name)
        elif target_type == VariableType.BOOLEAN:
            return self._coerce_to_boolean(value, var_name)

        return value

    @staticmethod
    def _coerce_to_string(value: Any) -> str:
        """Coerce any value to string. Always safe."""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, int | float):
            return str(value)
        if isinstance(value, str):
            return value
        return str(value)

    @staticmethod
    def _coerce_to_number(value: Any, var_name: str) -> int | float:
        """Coerce a value to number. Raises VAR_002 on failure."""
        if isinstance(value, bool):
            # bool is subclass of int in Python, but we treat it as type mismatch
            raise VariableResolutionError(
                code="VAR_002",
                message=f"Cannot coerce boolean to number for variable '{var_name}'",
                reference=f"vars.{var_name}",
            )
        if isinstance(value, int | float):
            return value
        if isinstance(value, str):
            try:
                # Try int first, then float
                if "." in value or "e" in value.lower():
                    return float(value)
                return int(value)
            except (ValueError, OverflowError) as err:
                raise VariableResolutionError(
                    code="VAR_002",
                    message=f"Cannot coerce string '{value}' to number for variable '{var_name}'",
                    reference=f"vars.{var_name}",
                ) from err
        raise VariableResolutionError(
            code="VAR_002",
            message=f"Cannot coerce {type(value).__name__} to number for variable '{var_name}'",
            reference=f"vars.{var_name}",
        )

    @staticmethod
    def _coerce_to_boolean(value: Any, var_name: str) -> bool:
        """Coerce a value to boolean. Raises VAR_002 on failure."""
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            lower = value.lower()
            if lower == "true":
                return True
            if lower == "false":
                return False
            raise VariableResolutionError(
                code="VAR_002",
                message=f"Cannot coerce string '{value}' to boolean for variable '{var_name}'. "
                f"Expected 'true' or 'false'",
                reference=f"vars.{var_name}",
            )
        raise VariableResolutionError(
            code="VAR_002",
            message=f"Cannot coerce {type(value).__name__} to boolean for variable '{var_name}'",
            reference=f"vars.{var_name}",
        )

    @staticmethod
    def _validate_constraints(value: Any, var_def: VariableDefinition) -> None:
        """Validate a value against variable definition constraints.

        Raises VAR_002 on constraint violation.
        """
        validations = var_def.validations
        if validations is None:
            return

        # min/max for numbers
        if isinstance(value, int | float) and not isinstance(value, bool):
            if validations.min is not None and value < validations.min:
                raise VariableResolutionError(
                    code="VAR_002",
                    message=f"Variable '{var_def.name}' value {value} is below "
                    f"minimum {validations.min}",
                    reference=f"vars.{var_def.name}",
                )
            if validations.max is not None and value > validations.max:
                raise VariableResolutionError(
                    code="VAR_002",
                    message=f"Variable '{var_def.name}' value {value} exceeds "
                    f"maximum {validations.max}",
                    reference=f"vars.{var_def.name}",
                )

        # enum for strings
        if (
            isinstance(value, str)
            and validations.enum is not None
            and value not in validations.enum
        ):
            raise VariableResolutionError(
                code="VAR_002",
                message=f"Variable '{var_def.name}' value '{value}' not in "
                f"allowed values: {validations.enum}",
                reference=f"vars.{var_def.name}",
            )

        # regex pattern for strings
        if (
            isinstance(value, str)
            and validations.pattern is not None
            and not re.fullmatch(validations.pattern, value)
        ):
            raise VariableResolutionError(
                code="VAR_002",
                message=f"Variable '{var_def.name}' value '{value}' does not match "
                f"pattern '{validations.pattern}'",
                reference=f"vars.{var_def.name}",
            )

    # ------------------------------------------------------------------
    # String resolution (template processing)
    # ------------------------------------------------------------------

    def resolve_string(self, template: str, context: ResolutionContext) -> str:
        """Resolve all ``{{...}}`` references in a string template.

        Handles escaping: ``\\{{`` produces literal ``{{`` in output.
        """
        if not isinstance(template, str):
            return template

        # Quick check: no variable references at all
        if "{{" not in template:
            return template

        def _replace_match(match: re.Match) -> str:
            ref = match.group(1).strip()
            value = self.resolve_variable(ref, context)
            return str(value) if value is not None else ""

        # Resolve all {{...}} references
        result = _VAR_PATTERN.sub(_replace_match, template)

        # Unescape \\{{ → {{
        result = _ESCAPE_PATTERN.sub(r"\1", result)

        return result

    def resolve_value(self, value: Any, context: ResolutionContext) -> Any:
        """Resolve variable references in any value type.

        - str: resolve template references
        - dict: resolve all values recursively
        - list: resolve all items recursively
        - other: return as-is
        """
        if isinstance(value, str):
            # Check if the entire string is a single reference
            # (return typed value, not stringified)
            match = _VAR_PATTERN.fullmatch(value)
            if match:
                ref = match.group(1).strip()
                return self.resolve_variable(ref, context)
            return self.resolve_string(value, context)
        if isinstance(value, dict):
            return self._resolve_dict(value, context)
        if isinstance(value, list):
            return [self.resolve_value(item, context) for item in value]
        return value

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _resolve_dict(self, d: dict[str, Any], context: ResolutionContext) -> dict[str, Any]:
        """Resolve all variable references in a dictionary."""
        return {k: self.resolve_value(v, context) for k, v in d.items()}

    def _walk_dict(
        self,
        data: dict[str, Any],
        path: list[str],
        reference: str,
    ) -> Any:
        """Walk a nested dict using a dotted path."""
        if not path:
            return data

        current: Any = data
        for i, key in enumerate(path):
            if isinstance(current, dict):
                if key not in current:
                    traversed = ".".join(path[: i + 1])
                    raise VariableResolutionError(
                        code="VAR_001",
                        message=f"Key '{key}' not found at path '{traversed}'",
                        reference=reference,
                    )
                current = current[key]
            else:
                traversed = ".".join(path[:i])
                raise VariableResolutionError(
                    code="VAR_001",
                    message=f"Cannot traverse into non-dict value at '{traversed}'",
                    reference=reference,
                )
        return current

    def _walk_nested(
        self,
        value: Any,
        path: list[str],
        reference: str,
    ) -> Any:
        """Walk into a value using remaining path segments."""
        if not path:
            return value
        if isinstance(value, dict):
            return self._walk_dict(value, path, reference)
        raise VariableResolutionError(
            code="VAR_001",
            message=f"Cannot traverse path into non-dict value for '{reference}'",
            reference=reference,
        )

    def _validate_dict_references(
        self,
        d: dict[str, Any],
        errors: list[ValidationError],
    ) -> None:
        """Validate all variable references in a dict (syntax check only)."""
        for value in d.values():
            if isinstance(value, str):
                for match in _VAR_PATTERN.finditer(value):
                    ref = match.group(1).strip()
                    parts = ref.split(".")
                    if parts and parts[0] not in NAMESPACES:
                        errors.append(
                            ValidationError(
                                code="VAR_005",
                                message=f"Invalid namespace '{parts[0]}' in "
                                f"reference '{{{{{{{{ref}}}}}}}}'. "
                                f"Must be one of: {', '.join(NAMESPACES)}",
                            )
                        )
            elif isinstance(value, dict):
                self._validate_dict_references(value, errors)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        self._validate_dict_references(item, errors)
                    elif isinstance(item, str):
                        for match in _VAR_PATTERN.finditer(item):
                            ref = match.group(1).strip()
                            parts = ref.split(".")
                            if parts and parts[0] not in NAMESPACES:
                                errors.append(
                                    ValidationError(
                                        code="VAR_005",
                                        message=f"Invalid namespace '{parts[0]}' "
                                        f"in reference '{{{{{{{{ref}}}}}}}}'. "
                                        f"Must be one of: {', '.join(NAMESPACES)}",
                                    )
                                )


# ---------------------------------------------------------------------------
# Step Hash Computation (V1.1)
# ---------------------------------------------------------------------------


def compute_step_hash(
    pipeline_version_hash: str,
    step_config: dict,
    dependency_hashes: list[str] | None = None,
) -> str:
    """Compute a deterministic SHA256 hash for a pipeline step.

    Formula: SHA256(pipeline_version_hash + canonical(step_config) + sorted(dependency_hashes))

    Args:
        pipeline_version_hash: Hash of the pipeline version.
        step_config: The step's configuration dict.
        dependency_hashes: Hashes of upstream dependency steps.

    Returns:
        Hex-encoded SHA256 hash string.
    """
    hasher = hashlib.sha256()
    hasher.update(pipeline_version_hash.encode("utf-8"))
    canonical = json.dumps(step_config, sort_keys=True, default=str)
    hasher.update(canonical.encode("utf-8"))
    if dependency_hashes:
        for dep_hash in sorted(dependency_hashes):
            hasher.update(dep_hash.encode("utf-8"))
    return hasher.hexdigest()
