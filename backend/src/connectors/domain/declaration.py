"""What a connector type declares about its settings, and what its worker answers.

A connector template declares:

* ``parameters`` — the connector's own settings;
* ``source_parameters`` — the settings each selected source carries (a source may
  override every one of them);
* ``capabilities`` — the closed set of things its worker answers.

Both parameter lists use the platform's one parameter language
(:mod:`shared_utilities.parameters`), the same one node manifests use, so the form a
person fills in and the JSON Schema the platform validates against are generated from
one declaration and cannot disagree. Nothing in this module knows any connector type:
the connectors service, the provisioner and the wizard read a type's settings from its
declaration, not from code written for that type.

A template that declares ``parameters`` is on the declared model and must also declare
``capabilities``. Published versions without ``parameters`` predate the model; their
free-form ``capabilities`` block (``events`` / ``features``) is read by nothing, and
:func:`declaration_of` reports them as undeclared rather than guessing.

A template may also list ``immutable_parameters``: top-level settings fixed when the
connector is created (an S3 connector's bucket), because
changing them would mean a different connector rather than an edited one.

And ``integration_checks``: connection checks on top-level ``integration_reference``
parameters, run when a connector is created or the setting changes
(:mod:`domain.integration_checks`). Each names the ``parameter``, a ``purpose``
(``read`` / ``write`` / ``webhook``, which the integration's provider probe interprets),
and optionally ``required_when`` (``{field, equals}``, the shape of ``visible_when``),
``distinct_from`` and ``same_endpoint_as`` (other top-level integration references).
One parameter may carry one check per purpose: a TAMS write integration is checked for
cut writeback (``write``) and for webhook mode (``webhook``), each under its own
condition.

Settings are stored and served verbatim under the declared names. ``null`` means "not
set" for any parameter that is not ``nullable``, so a form may send an empty optional
field as ``null`` and an update may clear a setting back to its default
(:func:`merge_patch`, RFC 7386).
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urlsplit

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from shared_utilities.parameters import (
    Parameter,
    ParameterType,
    generate_config_schema,
    validate_parameters,
)

__all__ = [
    "CAPABILITIES",
    "CHECK_ERROR_CODES",
    "ConfigInvalid",
    "ConnectorDeclaration",
    "DeclarationError",
    "IntegrationCheck",
    "declaration_of",
    "merge_patch",
]

#: What a connector's worker can be asked to do. Closed: the platform routes each to a
#: generic endpoint, so a name it does not know is a capability nothing could call.
CAPABILITIES = frozenset(
    {
        "browse",  # list what is in the remote system, as a tree
        "notify",  # the remote system pushes changes to Media Lake
        "poll",  # the worker checks the remote system on a schedule
        "sources",  # the connector watches sources managed through the sources API
        "sync",  # a full re-scan on demand
        "read_range",  # read a time range of a source's media
        "upload",  # write objects into the remote system
        # The worker creates new sources in the remote system for the derived assets it
        # mints (a live source's hour cuts). The platform routes purge clean-up
        # (``forget_cut``) and the watch check (``check_watchable``) only to these.
        "create_derived_asset_sources",
        # The worker publishes the connector's own events on the platform bus (TAMS 1.0.0:
        # the TAMS store events). Its role gains
        # ``events:PutEvents`` conditioned on the source and detail types the type
        # publishes, conditional state writes (``dynamodb:UpdateItem``) and
        # ``EVENT_BUS_NAME``; the watch check (``check_watchable``) is asked of it too.
        "publish_events",
        # The remote system's sources can be previewed before a connector of this type
        # exists (the media service's preview surface).
        "source_preview",
    }
)


#: The error code a refused integration check answers with, per declared purpose. A
#: ``webhook`` check is made on the write integration, so it answers with that code.
CHECK_ERROR_CODES = {
    "write": "WRITE_INTEGRATION_INVALID",
    "read": "READ_INTEGRATION_INVALID",
    "webhook": "WRITE_INTEGRATION_INVALID",
}

_CHECK_KEYS = frozenset(
    {"parameter", "purpose", "required_when", "distinct_from", "same_endpoint_as"}
)


@dataclass(frozen=True)
class IntegrationCheck:
    """A connection check a template declares on one of its integration references."""

    parameter: str
    purpose: str
    #: ``(field, equals)``: the check's value is required while ``field`` equals it.
    required_when: tuple[str, Any] | None = None
    distinct_from: str | None = None
    same_endpoint_as: str | None = None

    @property
    def error_code(self) -> str:
        return CHECK_ERROR_CODES[self.purpose]


class DeclarationError(ValueError):
    """A template declares its settings or capabilities in a shape the platform rejects."""


class ConfigInvalid(ValueError):
    """Connector or source settings that do not satisfy the type's declaration.

    ``errors`` lists ``{"path": "a.b", "message": "..."}``, one per problem, so a form
    can put each message beside its field.
    """

    def __init__(self, errors: Sequence[Mapping[str, str]]) -> None:
        self.errors = [dict(e) for e in errors]
        summary = "; ".join(f"{e['path'] or '(settings)'}: {e['message']}" for e in self.errors)
        super().__init__(summary or "invalid settings")


@dataclass(frozen=True)
class ConnectorDeclaration:
    """A connector type's declared settings and capabilities."""

    parameters: tuple[Parameter, ...] = ()
    source_parameters: tuple[Parameter, ...] = ()
    capabilities: tuple[str, ...] = ()
    #: Top-level settings that cannot change after the connector is created.
    immutable_parameters: tuple[str, ...] = ()
    #: Connection checks on integration references, in declaration order.
    integration_checks: tuple[IntegrationCheck, ...] = ()
    #: Whether the template is on the declared model at all (it declares ``parameters``).
    declared: bool = False

    def config_schema(self) -> dict[str, Any]:
        """JSON Schema for the connector's settings. Unknown keys are refused at every depth."""
        return _closed(self.parameters, generate_config_schema(list(self.parameters)))

    def source_config_schema(self) -> dict[str, Any]:
        """JSON Schema for one source's settings, after defaults are applied."""
        return _closed(self.source_parameters, generate_config_schema(list(self.source_parameters)))

    def validate_config(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        """The connector's settings with defaults applied, or :class:`ConfigInvalid`."""
        return _validated(self.parameters, self.config_schema(), values)

    def validate_source_config(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        """One source's settings with defaults applied, or :class:`ConfigInvalid`."""
        return _validated(self.source_parameters, self.source_config_schema(), values)

    def changed_immutable(self, before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
        """The immutable settings whose values differ between two configurations."""
        return [name for name in self.immutable_parameters if before.get(name) != after.get(name)]

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def integration_references(self, config: Mapping[str, Any]) -> list[str]:
        """The integration ids a connector's settings name (top-level
        ``integration_reference`` parameters), in declaration order.

        How the provisioner learns which integration secrets a worker may read without
        knowing the type: a live-source connector's ``integrationId``, say.
        """
        ids: list[str] = []
        for p in self.parameters:
            if p.type is not ParameterType.INTEGRATION_REFERENCE:
                continue
            value = config.get(p.name)
            values = value if isinstance(value, list) else [value]
            for item in values:
                if isinstance(item, str) and item.strip() and item.strip() not in ids:
                    ids.append(item.strip())
        return ids

    def as_wire(self) -> dict[str, Any]:
        """The declaration as the catalog serves it to the wizard.

        ``defaults`` / ``sourceDefaults`` are the declared defaults applied to nothing —
        what the service fills in — so a form starts from exactly the server's defaults.
        """
        return {
            "declared": self.declared,
            "parameters": [_param_wire(p) for p in self.parameters],
            "sourceParameters": [_param_wire(p) for p in self.source_parameters],
            "capabilities": list(self.capabilities),
            "immutableParameters": list(self.immutable_parameters),
            "configSchema": self.config_schema() if self.declared else None,
            "sourceConfigSchema": self.source_config_schema() if self.declared else None,
            "defaults": _with_defaults(self.parameters, {}),
            "sourceDefaults": _with_defaults(self.source_parameters, {}),
        }


def declaration_of(
    template: Mapping[str, Any] | None, *, strict: bool = False
) -> ConnectorDeclaration:
    """Read a type's declaration out of a catalog row's ``template``.

    ``strict`` raises :class:`DeclarationError` — the authoring check over shipped
    templates. Read paths are lenient: a declaration the platform cannot use is reported
    as undeclared rather than failing the catalog, because a published template is
    immutable and a read that refused it would refuse forever.
    """
    template = template or {}
    if template.get("parameters") is None:
        if strict and (
            template.get("source_parameters") is not None
            or template.get("immutable_parameters") is not None
            or template.get("integration_checks") is not None
        ):
            raise DeclarationError(
                "source_parameters, immutable_parameters and integration_checks need "
                "parameters (it may be [])"
            )
        return ConnectorDeclaration()
    try:
        parameters = _parameters(template.get("parameters"), "parameters")
        source_parameters = _parameters(
            template.get("source_parameters") or [], "source_parameters"
        )
        capabilities = _capabilities(template.get("capabilities"))
        immutable = _immutable(template.get("immutable_parameters"), parameters)
        checks = _integration_checks(template.get("integration_checks"), parameters)
    except DeclarationError:
        if strict:
            raise
        return ConnectorDeclaration()
    return ConnectorDeclaration(
        parameters=parameters,
        source_parameters=source_parameters,
        capabilities=capabilities,
        immutable_parameters=immutable,
        integration_checks=checks,
        declared=True,
    )


def merge_patch(target: Any, patch: Any) -> Any:
    """Apply a JSON merge patch (RFC 7386): objects merge, ``null`` removes, the rest replaces.

    How an update changes stored settings: ``{"prefixFilter": {"include": ["a/"]}}``
    changes one list and keeps its siblings; ``{"maxConcurrency": null}`` clears a
    setting back to its default.
    """
    if not isinstance(patch, Mapping):
        return copy.deepcopy(patch)
    result = dict(target) if isinstance(target, Mapping) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


#: ``{sibling}`` in an ``api:`` options source: the request carries the sibling's value.
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _parameters(raw: Any, field: str) -> tuple[Parameter, ...]:
    if not isinstance(raw, list):
        raise DeclarationError(f"{field} must be a list, not {type(raw).__name__}")
    try:
        parsed = [Parameter.model_validate(item) for item in raw]
        validate_parameters(parsed)
    except (ValidationError, ValueError) as exc:
        raise DeclarationError(f"{field}: {exc}") from exc
    _check_option_sources(parsed, field)
    return tuple(parsed)


def _check_option_sources(params: Sequence[Parameter], field: str) -> None:
    """An ``api:`` options source may name only its declared ``depends_on`` sibling, and
    its ``sets=`` hint (an option that also fills siblings) only siblings.

    ``api:/integrations/options?integrationId={integrationId}&sets=endpoint:endpoint``
    reads the options for the chosen integration, and picking one also fills the
    sibling ``endpoint`` from the option's ``endpoint``.
    """
    names = {p.name for p in params}
    for p in params:
        if p.children:
            _check_option_sources(p.children, f"{field}.{p.name}")
        source = p.options_source or ""
        if not source.startswith("api:"):
            continue
        for placeholder in _PLACEHOLDER.findall(source):
            if placeholder != p.depends_on:
                raise DeclarationError(
                    f"{field}.{p.name}: options_source names {{{placeholder}}}, "
                    f"which is not its depends_on ({p.depends_on!r})"
                )
        query = parse_qs(urlsplit(source[len("api:") :]).query)
        for pair in ",".join(query.get("sets", [])).split(","):
            target = pair.split(":", 1)[0].strip()
            if target and (target not in names or target == p.name):
                raise DeclarationError(
                    f"{field}.{p.name}: options_source sets {target!r}, which is not a sibling"
                )


def _capabilities(raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list):
        raise DeclarationError(
            "capabilities must be a list of "
            f"{sorted(CAPABILITIES)} on a template that declares parameters"
        )
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or item not in CAPABILITIES:
            raise DeclarationError(f"unknown capability {item!r}; known: {sorted(CAPABILITIES)}")
        if item not in out:
            out.append(item)
    return tuple(out)


def _immutable(raw: Any, parameters: Sequence[Parameter]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise DeclarationError("immutable_parameters must be a list of parameter names")
    names = {p.name for p in parameters}
    unknown = [item for item in raw if item not in names]
    if unknown:
        raise DeclarationError(f"immutable_parameters names no top-level parameter: {unknown}")
    return tuple(dict.fromkeys(raw))


def _integration_checks(raw: Any, parameters: Sequence[Parameter]) -> tuple[IntegrationCheck, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise DeclarationError("integration_checks must be a list")
    by_name = {p.name: p for p in parameters}
    references = {p.name for p in parameters if p.type is ParameterType.INTEGRATION_REFERENCE}
    checks: list[IntegrationCheck] = []
    for index, item in enumerate(raw):
        where = f"integration_checks[{index}]"
        if not isinstance(item, Mapping):
            raise DeclarationError(f"{where} must be an object")
        unknown = sorted(set(item) - _CHECK_KEYS)
        if unknown:
            raise DeclarationError(f"{where} has unknown keys: {unknown}")
        parameter = item.get("parameter")
        if parameter not in references:
            raise DeclarationError(
                f"{where}.parameter must name a top-level integration_reference parameter"
            )
        purpose = item.get("purpose")
        if purpose not in CHECK_ERROR_CODES:
            raise DeclarationError(f"{where}.purpose must be one of {sorted(CHECK_ERROR_CODES)}")
        if any(c.parameter == parameter and c.purpose == purpose for c in checks):
            raise DeclarationError(
                f"{where}: {parameter!r} already has a check for purpose {purpose!r}"
            )
        others: dict[str, str | None] = {}
        for key in ("distinct_from", "same_endpoint_as"):
            value = item.get(key)
            if value is not None and (value not in references or value == parameter):
                raise DeclarationError(
                    f"{where}.{key} must name another top-level integration_reference parameter"
                )
            others[key] = value
        required_when = item.get("required_when")
        condition: tuple[str, Any] | None = None
        if required_when is not None:
            if (
                not isinstance(required_when, Mapping)
                or set(required_when) != {"field", "equals"}
                or required_when.get("field") not in by_name
                or not isinstance(required_when.get("equals"), (str, int, float, bool))
            ):
                raise DeclarationError(
                    f"{where}.required_when must be {{field, equals}} naming a top-level parameter"
                )
            condition = (required_when["field"], required_when["equals"])
        checks.append(
            IntegrationCheck(
                parameter=parameter,
                purpose=purpose,
                required_when=condition,
                distinct_from=others["distinct_from"],
                same_endpoint_as=others["same_endpoint_as"],
            )
        )
    return tuple(checks)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def _closed(params: Sequence[Parameter], schema: dict[str, Any]) -> dict[str, Any]:
    """Refuse unknown keys in the settings object and in every group inside it.

    Only objects a ``group`` declares are closed: a ``json`` or ``keyvalue`` value is
    open by design, and a parameter with a verbatim ``value_schema`` keeps exactly the
    schema its author wrote.
    """
    schema = copy.deepcopy(schema)
    _close_object(params, schema)
    return schema


def _close_object(params: Sequence[Parameter], obj: dict[str, Any]) -> None:
    obj["additionalProperties"] = False
    properties = obj.get("properties") or {}
    for p in params:
        if p.type is not ParameterType.GROUP or not p.children or p.value_schema is not None:
            continue
        prop = properties.get(p.name)
        target = prop.get("items") if isinstance(prop, dict) and p.array else prop
        if isinstance(target, dict):
            _close_object(p.children, target)


def _without_nulls(params: Sequence[Parameter], values: Mapping[str, Any]) -> dict[str, Any]:
    """Drop ``null`` for every parameter that is not ``nullable``: null means "not set"."""
    by_name = {p.name: p for p in params}
    out: dict[str, Any] = {}
    for key, value in values.items():
        p = by_name.get(key)
        if value is None and (p is None or not p.nullable):
            if p is None:
                out[key] = value  # an unknown key stays, so the schema names it
            continue
        if p is not None and p.type is ParameterType.GROUP and p.children:
            if isinstance(value, Mapping) and not p.array:
                value = _without_nulls(p.children, value)
            elif isinstance(value, list) and p.array:
                value = [
                    _without_nulls(p.children, item) if isinstance(item, Mapping) else item
                    for item in value
                ]
        out[key] = value
    return out


def _with_defaults(params: Sequence[Parameter], values: Mapping[str, Any]) -> dict[str, Any]:
    """Apply defaults at every depth.

    An absent group is created only when something inside it has a default, so an
    optional group with nothing to fill stays absent rather than failing its own
    required children.
    """
    out = dict(values)
    for p in params:
        present = p.name in out
        if p.type is ParameterType.GROUP and p.children and p.value_schema is None:
            current = out.get(p.name)
            if p.array:
                if not present and p.default is not None:
                    current = copy.deepcopy(p.default)
                if isinstance(current, list):
                    out[p.name] = [
                        _with_defaults(p.children, item) if isinstance(item, Mapping) else item
                        for item in current
                    ]
                continue
            if not present:
                base = copy.deepcopy(p.default) if isinstance(p.default, Mapping) else {}
                filled = _with_defaults(p.children, base)
                if filled:
                    out[p.name] = filled
            elif isinstance(current, Mapping):
                out[p.name] = _with_defaults(p.children, current)
        elif not present and p.default is not None:
            out[p.name] = copy.deepcopy(p.default)
    return out


def _validated(
    params: Sequence[Parameter], schema: dict[str, Any], values: Mapping[str, Any] | None
) -> dict[str, Any]:
    if values is not None and not isinstance(values, Mapping):
        raise ConfigInvalid([{"path": "", "message": "settings must be an object"}])
    merged = _with_defaults(params, _without_nulls(params, dict(values or {})))
    errors = [
        {"path": ".".join(str(part) for part in error.absolute_path), "message": error.message}
        for error in sorted(
            Draft202012Validator(schema).iter_errors(merged), key=lambda e: list(e.absolute_path)
        )
    ]
    if errors:
        raise ConfigInvalid(errors)
    return merged


def _param_wire(p: Parameter) -> dict[str, Any]:
    """A parameter as the wizard reads it: its declared keys only, None dropped."""
    return p.model_dump(mode="json", exclude_none=True, exclude_defaults=True) | {
        "name": p.name,
        "type": p.type.value,
        "label": p.label,
        "required": p.required,
    }
