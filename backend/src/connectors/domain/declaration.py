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

And ``resources``: the runtime resources a type adds to its shape. Today one kind,
``functions``: extra worker functions, each fed by its own queue (a Box connector's
copy function). The shape itself (queue or poll) follows from ``capabilities``, so a
template written before ``resources`` existed declares none and is read as it always
was (:class:`WorkerFunction`).

And three blocks about where the files live and how the type is set up, parsed by
:mod:`domain.storage_blocks`: ``landing_bucket`` (the connector copies into a bucket
Media Lake makes for it), ``source_storage`` (where the
files come from) and ``setup`` (the template the customer deploys; it comes together with
the ``setup`` capability).

And ``identity``: ``web_identity.audience``, the one audience of the AWS web identity token
the type's worker signs in to the customer's cloud with. Only a type with a ``landing_bucket``
may declare it. The connector's role is granted ``sts:GetWebIdentityToken`` for exactly that
audience; no other type's role has the action.

Settings are stored and served verbatim under the declared names. ``null`` means "not
set" for any parameter that is not ``nullable``, so a form may send an empty optional
field as ``null`` and an update may clear a setting back to its default
(:func:`merge_patch`, RFC 7386).
"""

from __future__ import annotations

import copy
import dataclasses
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

from .profile_context import ContextError, parse_profile_context
from .published_events import CONNECTOR_DETAIL_TYPES
from .storage_blocks import (
    BlockError,
    LandingBucket,
    Setup,
    SetupSecret,
    SetupValue,
    SourceStorage,
    parse_landing_bucket,
    parse_setup,
    parse_source_storage,
)

__all__ = [
    "CAPABILITIES",
    "CHECK_ERROR_CODES",
    "S3_BUCKET_SETTING",
    "ConfigInvalid",
    "ConnectorDeclaration",
    "DeclarationError",
    "Identity",
    "IntegrationCheck",
    "LandingBucket",
    "Setup",
    "SetupSecret",
    "SetupValue",
    "SourceStorage",
    "WebhookDeclaration",
    "WorkerFunction",
    "declaration_of",
    "endpoint_made_at_create",
    "has_s3_storage_shape",
    "merge_patch",
    "uses_store_webhook",
    "version_policy_refusal",
    "webhook_needs_own_key",
]

#: The setting a type that watches a customer's S3 bucket names it with. A connector
#: with this setting, or with a landing bucket, has S3 storage.
S3_BUCKET_SETTING = "bucketName"

#: What a connector's worker can be asked to do. Closed: the platform routes each to a
#: generic endpoint, so a name it does not know is a capability nothing could call.
CAPABILITIES = frozenset(
    {
        "browse",  # list what is in the remote system, as a tree
        "notify",  # the remote system pushes changes to Media Lake
        "poll",  # the worker checks the remote system on a schedule
        "sources",  # the connector watches sources managed through the sources API
        "sync",  # a full re-scan on demand
        # The worker answers a bounded ``cleanup`` action before the connector is deleted
        # (the platform asks again until it says ``done``): it stops its work, aborts the
        # uploads it has open and removes its own state rows. A delete the worker could not
        # prepare for is refused and can be retried. Its role may update and delete its own
        # rows.
        "cleanup",
        # The worker answers a bounded, read-only ``stats`` action: a JSON summary of what
        # it holds for the connector's own page. The platform serves it on
        # ``GET /connectors/{id}/stats`` and does not read its content.
        "stats",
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
        # The customer deploys a template before the connector can work (the ``setup``
        # block). The worker answers a bounded, read-only ``check_setup`` action; the
        # connector waits in ``awaiting_setup`` until the check passes.
        "setup",
    }
)


#: The error code a refused integration check answers with, per declared purpose. A
#: ``webhook`` check is made on the write integration, so it answers with that code. A
#: ``webhook_signing`` check is made on the integration the endpoint's signing keys are
#: read from (the integrations service answers whether it holds one, never the key).
CHECK_ERROR_CODES = {
    "write": "WRITE_INTEGRATION_INVALID",
    "read": "READ_INTEGRATION_INVALID",
    "webhook": "WRITE_INTEGRATION_INVALID",
    "webhook_signing": "WEBHOOK_INTEGRATION_INVALID",
}

#: The purposes whose checks a webhook activation retry runs.
WEBHOOK_CHECK_PURPOSES = frozenset({"webhook", "webhook_signing"})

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


_WEBHOOK_KEYS = frozenset({"profile", "signing_keys_from", "context"})
_PROFILE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


@dataclass(frozen=True)
class WebhookDeclaration:
    """How a ``notify`` type's connector endpoint verifies a delivery.

    Without this block a type gets the platform's default: the endpoint reads the key in
    a secret the platform makes for the connector (the key the store is given), and the
    connector has a key to rotate. With it, ``profile`` names the endpoint profile of the
    webhooks service, and ``signing_keys_from`` names the integration reference whose
    secret holds the keys the sender signs with. The platform then makes no key secret:
    the keys belong to that integration, which is also where they are rotated.
    """

    profile: str
    #: A top-level ``integration_reference`` parameter, or ``None`` (a key secret of the
    #: connector's own).
    signing_keys_from: str | None = None
    #: ``(field, template)`` pairs for the endpoint profile's context
    #: (:mod:`domain.profile_context`), rendered when the endpoint is made.
    context: tuple[tuple[str, str], ...] = ()

    @property
    def keys_on_integration(self) -> bool:
        return self.signing_keys_from is not None


#: The longest ``identity.web_identity.audience``: the audience a token is asked for.
MAX_AUDIENCE_LENGTH = 256


@dataclass(frozen=True)
class Identity:
    """How a type's worker proves who it is to the customer's cloud with an AWS web identity
    token (``identity.web_identity``). The platform grants the connector's role
    ``sts:GetWebIdentityToken`` for exactly this audience, and for no other."""

    #: The exact audience of the token (no wildcard).
    web_identity_audience: str

    def as_wire(self) -> dict[str, Any]:
        return {"webIdentity": {"audience": self.web_identity_audience}}


#: A worker function's name: lower-case letters, 2 to 12 of them. It becomes part of
#: the function and queue names (``…-connector-{short id}-fn-{name}``).
_FUNCTION_NAME = re.compile(r"^[a-z]{2,12}$")
_FUNCTION_KEYS = frozenset(
    {
        "name",
        "handler",
        "timeout_seconds",
        "memory_mb",
        "ephemeral_storage_mb",
        "batch_size",
        "concurrency_setting",
        "concurrency",
    }
)
#: Lambda's own limits: a 30-minute timeout, 128 MB to 10 GB of memory and of /tmp.
MAX_FUNCTION_TIMEOUT_SECONDS = 1800
MAX_FUNCTIONS = 4


@dataclass(frozen=True)
class WorkerFunction:
    """An extra worker function a type declares, fed by a queue of its own.

    The connector's main worker (or anything holding the queue's URL, which the main
    worker receives as ``{NAME}_QUEUE_URL``) sends it work; the queue's event source
    mapping delivers ``batch_size`` messages at a time, and at most as many runs at
    once as the declared integer setting ``concurrency_setting`` says.
    """

    name: str
    handler: str
    timeout_seconds: int = 900
    memory_mb: int = 1024
    ephemeral_storage_mb: int = 512
    batch_size: int = 1
    #: A top-level integer parameter whose value caps concurrent runs (at least 2,
    #: Lambda's floor for an SQS mapping's maximum concurrency).
    concurrency_setting: str | None = None
    #: A fixed cap on concurrent runs, for a function the connector's settings do not size
    #: (at least 2, Lambda's floor). A function declares one cap at most.
    concurrency: int | None = None

    @property
    def queue_url_variable(self) -> str:
        """The main worker's environment variable that names this function's queue."""
        return f"{self.name.upper()}_QUEUE_URL"

    def max_concurrency(self, config: Mapping[str, Any]) -> int | None:
        """The concurrency cap: the connector's setting, the fixed one, or ``None``."""
        if not self.concurrency_setting:
            return self.concurrency
        value = config.get(self.concurrency_setting)
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return max(2, value)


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
    #: Extra worker functions the type's resources declare, in declaration order.
    functions: tuple[WorkerFunction, ...] = ()
    #: The detail types the worker publishes on the platform bus (``published_events``);
    #: empty for a version that declares none (the type's table in
    #: :mod:`published_events` then applies).
    published_events: tuple[str, ...] = ()
    #: How the type's connector endpoint verifies deliveries; ``None`` for the default.
    webhook: WebhookDeclaration | None = None
    #: Whether the template is on the declared model at all (it declares ``parameters``).
    declared: bool = False
    #: The published worker that registers copies, when the connector copies into a
    #: bucket Media Lake makes for it; else ``None``.
    landing_bucket: LandingBucket | None = None
    #: Where the files come from, for the record-only source root; else ``None``.
    source_storage: SourceStorage | None = None
    #: The template the customer deploys first; else ``None``.
    setup: Setup | None = None
    #: How the worker signs in with an AWS web identity token; else ``None``.
    identity: Identity | None = None

    @property
    def token_audience(self) -> str:
        """The one audience the connector's role may ask AWS for a web identity token for
        (the landing policy's ``token_audience``), or ``""`` for a type that declares none."""
        return self.identity.web_identity_audience if self.identity is not None else ""

    def config_schema(self) -> dict[str, Any]:
        """JSON Schema for the connector's settings. Unknown keys are refused at every depth."""
        return _closed(self.parameters, generate_config_schema(list(self.parameters)))

    def source_config_schema(self) -> dict[str, Any]:
        """JSON Schema for one source's settings, after defaults are applied."""
        return _closed(self.source_parameters, generate_config_schema(list(self.source_parameters)))

    def validate_config(self, values: Mapping[str, Any] | None) -> dict[str, Any]:
        """The connector's settings with defaults applied, or :class:`ConfigInvalid`."""
        return _validated(self.parameters, self.config_schema(), values)

    def with_optional_outputs(self) -> ConnectorDeclaration:
        """This declaration with each setting ``setup.outputs`` names no longer required.

        The customer types those settings back after they deploy their side, so the create
        form cannot ask for them, the provisioning run has none to read, and an
        ``awaiting_setup`` connector never has them: each of those validates with this.
        """
        outputs = set(self.setup.outputs) if self.setup is not None else set()
        if not outputs:
            return self
        return dataclasses.replace(
            self,
            parameters=tuple(
                p.model_copy(update={"required": False}) if p.name in outputs else p
                for p in self.parameters
            ),
        )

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
        wire: dict[str, Any] = {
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
        if self.landing_bucket is not None:
            wire["landingBucket"] = self.landing_bucket.as_wire()
        if self.source_storage is not None:
            wire["sourceStorage"] = self.source_storage.as_wire()
        if self.setup is not None:
            wire["setup"] = self.setup.as_wire()
        if self.identity is not None:
            wire["identity"] = self.identity.as_wire()
        return wire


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
            or template.get("resources") is not None
            or template.get("published_events") is not None
            or template.get("webhook") is not None
            or template.get("landing_bucket") is not None
            or template.get("source_storage") is not None
            or template.get("setup") is not None
            or template.get("identity") is not None
        ):
            raise DeclarationError(
                "source_parameters, immutable_parameters, integration_checks, "
                "resources, published_events, webhook, landing_bucket, "
                "source_storage, setup and identity need parameters (it may be [])"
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
        functions = _functions(template.get("resources"), parameters, capabilities)
        published = _published_events(template.get("published_events"), capabilities)
        webhook = _webhook(template.get("webhook"), parameters, capabilities)
        landing_bucket = _blocks(lambda: parse_landing_bucket(template.get("landing_bucket")))
        source_storage = _blocks(
            lambda: parse_source_storage(template.get("source_storage"), parameters)
        )
        setup = _blocks(
            lambda: parse_setup(
                template.get("setup"),
                parameters,
                capabilities,
                key_secret_exists="notify" in capabilities
                and not (webhook is not None and webhook.keys_on_integration),
            )
        )
        identity = _identity(template.get("identity"), landing_bucket)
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
        functions=functions,
        published_events=published,
        webhook=webhook,
        declared=True,
        landing_bucket=landing_bucket,
        source_storage=source_storage,
        setup=setup,
        identity=identity,
    )


def has_s3_storage_shape(declaration: ConnectorDeclaration) -> bool:
    """Whether a connector of this type will keep its files in an S3 bucket.

    True for a type that declares a landing bucket, or a setting naming a customer's
    bucket (:data:`S3_BUCKET_SETTING`). The version-retention and import-history
    settings, and storage tiering, are for these connectors. The record-level answer
    is :func:`domain.lifecycle_events.has_s3_storage`.
    """
    if declaration.landing_bucket is not None:
        return True
    return any(p.name == S3_BUCKET_SETTING for p in declaration.parameters)


def endpoint_made_at_create(declaration: ConnectorDeclaration) -> bool:
    """Whether the create run makes this type's public endpoint (design E20).

    A landing type that declares ``notify`` and a ``setup`` block: its events are always
    on, because the customer's own deployment needs the endpoint's address to be set up.
    Every other ``notify`` type, a landing type without ``setup`` included, follows the
    ingest-mode store-webhook lifecycle (:mod:`domain.ingest_mode`): its endpoint is made
    when webhook mode is turned on and removed when it is turned off.
    """
    return (
        declaration.landing_bucket is not None
        and declaration.setup is not None
        and declaration.supports("notify")
    )


def uses_store_webhook(declaration: ConnectorDeclaration) -> bool:
    """Whether the type can have the ingest-mode store-webhook lifecycle: it declares
    ``notify`` and its endpoint is not made by the create run."""
    return declaration.supports("notify") and not endpoint_made_at_create(declaration)


def webhook_needs_own_key(declaration: ConnectorDeclaration) -> bool:
    """Whether the platform makes a key secret for this ``notify`` type's endpoint.

    Never when the keys live on an integration. A type with a ``setup`` block gets one
    only when that block hands the customer a secret (``from: webhook_key``): a profile
    that proves the sender another way (a signed token) has no key to make. A type with no
    ``setup`` block gets the platform's default, a key of its own.
    """
    if not declaration.supports("notify"):
        return False
    if declaration.webhook is not None and declaration.webhook.keys_on_integration:
        return False
    if declaration.setup is None:
        return True
    return bool(declaration.setup.secrets)


def version_policy_refusal(
    declaration: ConnectorDeclaration, *, version_retention: Any = None, import_history: Any = None
) -> str | None:
    """Why a request's version policy is refused for this type, or ``None`` when it is not.

    ``versionRetention`` needs S3 storage. ``importHistory`` records an object's older
    S3 versions as history, so it needs a customer's S3 bucket (not a landing bucket,
    which holds only copies) and the batch-sync engine's listing; a type that copies
    from another system has no older S3 versions to import.
    """
    if version_retention is None and import_history is None:
        return None
    if not has_s3_storage_shape(declaration):
        return "versionRetention and importHistory apply to connectors with S3 storage only"
    if import_history is not None and declaration.landing_bucket is not None:
        return "importHistory does not apply to a connector that copies into a landing bucket"
    return None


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


def _int_in(
    item: Mapping[str, Any], key: str, default: int, low: int, high: int, where: str
) -> int:
    value = item.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise DeclarationError(f"{where}.{key} must be an integer from {low} to {high}")
    return value


def _webhook(
    raw: Any, parameters: Sequence[Parameter], capabilities: Sequence[str]
) -> WebhookDeclaration | None:
    if raw is None:
        return None
    if "notify" not in capabilities:
        raise DeclarationError("webhook needs the notify capability")
    if not isinstance(raw, Mapping) or set(raw) - _WEBHOOK_KEYS:
        raise DeclarationError(f"webhook may only have the keys {sorted(_WEBHOOK_KEYS)}")
    profile = raw.get("profile")
    if not isinstance(profile, str) or not _PROFILE_NAME.match(profile):
        raise DeclarationError("webhook.profile must be a lower-case profile name")
    source = raw.get("signing_keys_from")
    if source is not None:
        references = {p.name for p in parameters if p.type is ParameterType.INTEGRATION_REFERENCE}
        if source not in references:
            raise DeclarationError(
                "webhook.signing_keys_from must name a top-level integration_reference parameter"
            )
    try:
        context = parse_profile_context(raw.get("context"), [p.name for p in parameters])
    except ContextError as exc:
        raise DeclarationError(str(exc)) from exc
    return WebhookDeclaration(profile=profile, signing_keys_from=source, context=context)


def _blocks(parse: Any) -> Any:
    """Run one block parser, answering its refusal as a :class:`DeclarationError`."""
    try:
        return parse()
    except BlockError as exc:
        raise DeclarationError(str(exc)) from exc


def _identity(raw: Any, landing_bucket: LandingBucket | None) -> Identity | None:
    """``identity: {web_identity: {audience}}``: the one audience a connector's role may ask
    AWS for a web identity token for. Exact: a non-empty string of at most 256 characters
    with no ``*``. Only a type with a ``landing_bucket`` may declare it (the grant is a
    statement of the landing policy)."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or set(raw) != {"web_identity"}:
        raise DeclarationError("identity must be {web_identity: {audience}}")
    block = raw["web_identity"]
    if not isinstance(block, Mapping) or set(block) != {"audience"}:
        raise DeclarationError("identity.web_identity must be {audience}")
    audience = block["audience"]
    if not isinstance(audience, str) or not audience.strip():
        raise DeclarationError("identity.web_identity.audience must be a non-empty text")
    if len(audience) > MAX_AUDIENCE_LENGTH:
        raise DeclarationError(
            f"identity.web_identity.audience is at most {MAX_AUDIENCE_LENGTH} characters"
        )
    if "*" in audience:
        raise DeclarationError("identity.web_identity.audience must be exact: no *")
    if landing_bucket is None:
        raise DeclarationError("identity needs a landing_bucket")
    return Identity(web_identity_audience=audience)


def _published_events(raw: Any, capabilities: Sequence[str]) -> tuple[str, ...]:
    if raw is None:
        return ()
    if "publish_events" not in capabilities:
        raise DeclarationError("published_events needs the publish_events capability")
    if not isinstance(raw, list) or not raw:
        raise DeclarationError("published_events must be a non-empty list of detail types")
    for item in raw:
        if not isinstance(item, str) or item not in CONNECTOR_DETAIL_TYPES:
            raise DeclarationError(
                f"published_events names {item!r}, which is not a connector event; "
                f"known: {sorted(CONNECTOR_DETAIL_TYPES)}"
            )
    if len(set(raw)) != len(raw):
        raise DeclarationError("published_events lists a detail type twice")
    return tuple(raw)


def _functions(
    raw: Any, parameters: Sequence[Parameter], capabilities: Sequence[str]
) -> tuple[WorkerFunction, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, Mapping) or set(raw) - {"functions"}:
        raise DeclarationError("resources must be an object whose only key is functions")
    items = raw.get("functions", [])
    if not isinstance(items, list) or len(items) > MAX_FUNCTIONS:
        raise DeclarationError(f"resources.functions must be a list of at most {MAX_FUNCTIONS}")
    if items and "poll" not in capabilities:
        # The queue shape has one function and its ingestion queue; extra functions are
        # provisioned beside a poll shape's worker only.
        raise DeclarationError("resources.functions needs the poll capability")
    by_name = {p.name: p for p in parameters}
    out: list[WorkerFunction] = []
    for index, item in enumerate(items):
        where = f"resources.functions[{index}]"
        if not isinstance(item, Mapping):
            raise DeclarationError(f"{where} must be an object")
        unknown = sorted(set(item) - _FUNCTION_KEYS)
        if unknown:
            raise DeclarationError(f"{where} has unknown keys: {unknown}")
        name = item.get("name")
        if not isinstance(name, str) or not _FUNCTION_NAME.match(name):
            raise DeclarationError(f"{where}.name must be 2 to 12 lower-case letters")
        if any(f.name == name for f in out):
            raise DeclarationError(f"{where}.name {name!r} is declared twice")
        handler = item.get("handler")
        if not isinstance(handler, str) or not re.match(
            r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$", handler
        ):
            raise DeclarationError(f"{where}.handler must be module.function")
        setting = item.get("concurrency_setting")
        if setting is not None:
            param = by_name.get(setting)
            if param is None or param.type is not ParameterType.NUMBER or not param.integer:
                raise DeclarationError(
                    f"{where}.concurrency_setting must name a top-level integer parameter"
                )
            if param.min is None or param.min < 2:
                raise DeclarationError(
                    f"{where}.concurrency_setting {setting!r} must declare min of at least 2"
                )
        concurrency = None
        if "concurrency" in item:
            if setting is not None:
                raise DeclarationError(
                    f"{where} declares concurrency_setting and concurrency; keep one"
                )
            concurrency = _int_in(item, "concurrency", 2, 2, 1000, where)
        out.append(
            WorkerFunction(
                name=name,
                handler=handler,
                timeout_seconds=_int_in(
                    item, "timeout_seconds", 900, 1, MAX_FUNCTION_TIMEOUT_SECONDS, where
                ),
                memory_mb=_int_in(item, "memory_mb", 1024, 128, 10240, where),
                ephemeral_storage_mb=_int_in(item, "ephemeral_storage_mb", 512, 512, 10240, where),
                batch_size=_int_in(item, "batch_size", 1, 1, 10, where),
                concurrency_setting=setting,
                concurrency=concurrency,
            )
        )
    return tuple(out)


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
