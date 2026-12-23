"""Endpoint management — create, update, rotate, revoke, test, replay, settings.

Pure orchestration over ports (the API Lambda wires DynamoDB/Secrets Manager/S3/
EventBridge adapters in). Every operation is scoped by the CALLER's tenant, taken from
the token by the route layer; an endpoint id from the path is only ever looked up
inside that tenant's partition.

Secrets are owned by this domain (``infra/secret_store``): a verifier's ``secretRef``
names one of the endpoint's own secrets. A generated value is returned exactly once.
"""

from __future__ import annotations

import base64
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic.alias_generators import to_camel

from shared_utilities.webhooks.verifiers import (
    AuthPolicy,
    InboundRequest,
    SecretMaterial,
    VerifierConfigError,
    VerifierSpec,
    evaluate_policy,
    validate_verifier,
)

from . import ids
from .connector_profiles import DEFAULT_PROFILE, PROFILES, ConnectorProfile
from .events import build_webhook_received
from .mapping import MappingError, apply_mapping, compile_mapping
from .models import (
    BodyRef,
    Endpoint,
    EndpointKind,
    EndpointMapping,
    EndpointSecret,
    EndpointStatus,
    EndpointTarget,
    PlatformWebhookLimits,
    ProfileContext,
    TenantWebhookSettings,
)
from .policy_rules import PolicyNotPermitted, validate_policy_for_save

__all__ = [
    "ConnectorEndpointRules",
    "CreateCallback",
    "CreateConnectorEndpoint",
    "CreateEndpoint",
    "generate_secret",
    "ManagementError",
    "ManagementService",
    "SecretSpec",
    "UpdateConnectorEndpoint",
    "UpdateEndpoint",
    "endpoint_view",
]

MIN_GRACE_SECONDS = 300
MAX_GRACE_SECONDS = 7 * 86400
MAX_SECRETS_PER_ENDPOINT = 4
GENERATABLE = frozenset({"hmac", "standard_webhooks", "bearer", "token"})


_PREVIEW_BODY = BodyRef(bucket="", key="", content_type="", size=0, sha256="")


def generate_secret(kind: str) -> str:
    """A fresh 256-bit secret in the format the verifier ``kind`` expects."""
    raw = secrets.token_bytes(32)
    if kind == "standard_webhooks":
        return "whsec_" + base64.b64encode(raw).decode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class ManagementError(Exception):
    """A refusal the API maps to a 4xx. ``status`` is the HTTP status."""

    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(message)


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


class _Req(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, alias_generator=to_camel)


class SecretSpec(_Req):
    """One secret to create: generated (``generate``) or provided once (``value``)."""

    ref: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    generate: Literal["hmac", "standard_webhooks", "bearer", "token"] | None = None
    value: str | None = Field(default=None, min_length=16, max_length=4096)

    @model_validator(mode="after")
    def _one(self) -> SecretSpec:
        if (self.generate is None) == (self.value is None):
            raise ValueError("a secret needs exactly one of generate or value")
        return self


class CreateEndpoint(_Req):
    kind: EndpointKind
    target: EndpointTarget = Field(default_factory=EndpointTarget)
    auth: AuthPolicy
    secrets: list[SecretSpec] = Field(default_factory=list, max_length=MAX_SECRETS_PER_ENDPOINT)
    mapping: EndpointMapping = Field(default_factory=EndpointMapping)
    description: str = Field(default="", max_length=500)


#: Completion sources a callback endpoint may resume: a parked pipeline step
#: (media-lake.nodes, resumed by the async-job router) or a Models Service job
#: (media-lake.models, woken by the Models wake worker). An AWS service completion must
#: come from that service's own EventBridge event, never a URL.
CALLBACK_EVENT_SOURCES = frozenset({"media-lake.nodes", "media-lake.models"})
MIN_CALLBACK_TTL_SECONDS = 60
MAX_CALLBACK_TTL_SECONDS = 7 * 86400

#: The fields a callback maps from its delivery. ``request_id`` lets the Models wake
#: worker drop a delivery that names some other provider request (fal and Higgsfield
#: both send it); for a pipeline-step callback it is simply absent.
_CALLBACK_FIELDS = {
    "status": "status",
    "output": "output",
    "error": "error",
    "request_id": "request_id",
}

#: Senders whose delivery is not shaped that way, and the fields read from it instead.
_SENDER_CALLBACK_FIELDS: dict[str, dict[str, str]] = {
    # AudioShake POSTs its whole Task object, unsigned, each time a target completes or
    # fails. Only the task's top-level ``id`` is read, as ``request_id``: the targets
    # carry presigned links to tenant media, which must not ride the event, and an
    # unsigned body's statuses are not trusted — the worker re-reads the task.
    "audioshake": {"request_id": "id"},
}


class CreateCallback(_Req):
    """A single-use, expiring URL that resumes one parked pipeline step."""

    event_source: str = Field(min_length=1, max_length=128)
    job_id: str = Field(min_length=1, max_length=256, pattern=r"^[A-Za-z0-9_\-:.]+$")
    expires_in_seconds: int = Field(ge=MIN_CALLBACK_TTL_SECONDS, le=MAX_CALLBACK_TTL_SECONDS)
    #: Also require a Standard Webhooks signature (the secret is returned once).
    signed: bool = False
    #: The sender's own signature scheme, for a provider that signs its callbacks
    #: (fal). Exclusive with ``signed``.
    provider_verifier: Literal["fal"] | None = None
    #: For ``provider_verifier="fal"``: the fal account the job runs under.
    expected_user_id: str | None = Field(default=None, max_length=256)
    #: The sender, when its delivery is not shaped like fal's and Higgsfield's: selects
    #: which fields are read from it (``_SENDER_CALLBACK_FIELDS``). AudioShake cannot
    #: sign, so its callback is URL-only like Higgsfield's.
    provider: Literal["audioshake"] | None = None
    description: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def _one_scheme(self) -> CreateCallback:
        if self.signed and self.provider_verifier:
            raise ValueError("signed and providerVerifier are exclusive")
        if self.provider == "audioshake" and (self.signed or self.provider_verifier):
            # Either would refuse every delivery: AudioShake's webhooks carry no signature.
            raise ValueError("an audioshake callback is URL-only: no signed, no providerVerifier")
        return self


class UpdateEndpoint(_Req):
    auth: AuthPolicy | None = None
    #: Secrets to ADD. Existing refs are rotated through ``rotate``, not here.
    add_secrets: list[SecretSpec] = Field(default_factory=list, alias="addSecrets", max_length=4)
    remove_secrets: list[str] = Field(default_factory=list, alias="removeSecrets", max_length=4)
    mapping: EndpointMapping | None = None
    description: str | None = Field(default=None, max_length=500)
    #: Users may only enable or disable. Lifecycle states are system-owned.
    status: Literal["active", "disabled"] | None = None


#: Kinds whose records only a platform service may write: a callback through
#: ``create_callback`` (its event-source and TTL rules), a connector through
#: ``create_connector_endpoint`` (its queue, secret and policy are trusted by the ingress).
RESERVED_KINDS = frozenset({EndpointKind.CALLBACK, EndpointKind.CONNECTOR})

#: A connector's id as the connectors service mints it.
_CONNECTOR_ID = r"^[A-Za-z0-9][A-Za-z0-9-]{7,63}$"
#: Characters of a connector id used in its resource names (``ConnectorResourceNames``).
CONNECTOR_SHORT_ID_LENGTH = 8


class ProfileContextRequest(_Req):
    """The values a connector profile's policy is built from (``ProfileContext``).

    Accepted only on the connector-endpoint routes, which only the connectors service
    may call; the user-facing create and update requests forbid the field.
    """

    audience: str | None = Field(default=None, min_length=1, max_length=512)
    sender: str | None = Field(default=None, min_length=1, max_length=320)


class CreateConnectorEndpoint(_Req):
    """Mint (or return) the one endpoint a connector's store webhook posts to.

    Service identity only (``connectors-service``). Everything else on the record is
    system-assigned from the connector type's profile (``connector_profiles``): the auth
    policy, the secrets it reads, the hint mapping, the limits.
    """

    connector_id: str = Field(pattern=_CONNECTOR_ID)
    queue_url: str = Field(min_length=1, max_length=512)
    #: The connector's key secret. Required for a profile that reads a secret, and refused
    #: for one that has none (``ConnectorProfile.secrets``).
    secret_arn: str | None = Field(default=None, min_length=1, max_length=2048)
    #: The connector type's profile. The default is the profile every caller sent before
    #: profiles existed (:data:`models.LEGACY_CONNECTOR_PROFILE`).
    profile: str = Field(default=DEFAULT_PROFILE, min_length=1, max_length=32)
    #: Optional source restriction for a store whose egress is fixed:
    #: adds the ``ip_allowlist`` verifier beside the key (mode ``all``).
    ip_allowlist: list[str] | None = Field(default=None, min_length=1, max_length=64)
    #: Values the profile's policy needs (``ConnectorProfile.context_fields``).
    profile_context: ProfileContextRequest | None = None


class UpdateConnectorEndpoint(_Req):
    #: ``paused`` while the connector is paused (503 + Retry-After to the store).
    status: Literal["active", "paused"] | None = None
    #: Replace the source restriction; an empty list removes it.
    ip_allowlist: list[str] | None = Field(default=None, max_length=64)
    #: Set profile context fields (the audience is the endpoint's own address, known only
    #: after the create). Fields not sent keep their stored value.
    profile_context: ProfileContextRequest | None = None


@dataclass(frozen=True)
class ConnectorEndpointRules:
    """What a connector endpoint's queue URL and secret ARN must look like here."""

    resource_prefix: str
    environment: str
    region: str
    account_id: str

    def queue_url(self, connector_id: str) -> str:
        short = connector_id[:CONNECTOR_SHORT_ID_LENGTH]
        return (
            f"https://sqs.{self.region}.amazonaws.com/{self.account_id}/"
            f"{self.resource_prefix}-{self.environment}-connector-{short}-hooks.fifo"
        )

    def secret_arn_matches(
        self,
        arn: str,
        *,
        tenant_id: str,
        connector_id: str,
        profile: ConnectorProfile = PROFILES[DEFAULT_PROFILE],
    ) -> bool:
        base = f"{self.resource_prefix}-{self.environment}/{tenant_id}/"
        pattern = (
            rf"^arn:aws:secretsmanager:{re.escape(self.region)}:{re.escape(self.account_id)}:"
            rf"secret:{re.escape(base)}{profile.secret_name(connector_id)}-[A-Za-z0-9]{{6}}$"
        )
        return re.match(pattern, arn) is not None


# ---------------------------------------------------------------------------
# Ports
# ---------------------------------------------------------------------------


class EndpointRepository(Protocol):
    def get_for_tenant(self, tenant_id: str, endpoint_id: str) -> Endpoint | None: ...
    def put(self, endpoint: Endpoint) -> None: ...
    def list_for_tenant(
        self, tenant_id: str, *, kind: str | None, limit: int, cursor: str | None
    ) -> tuple[list[Endpoint], str | None]: ...
    def by_pipeline(self, tenant_id: str, pipeline_id: str) -> list[Endpoint]: ...
    def by_connector(self, tenant_id: str, connector_id: str) -> list[Endpoint]: ...
    def count_for_tenant(self, tenant_id: str) -> int: ...


class SettingsRepository(Protocol):
    def tenant(self, tenant_id: str) -> TenantWebhookSettings: ...
    def put(self, tenant_id: str, settings: TenantWebhookSettings) -> None: ...


class SecretWriter(Protocol):
    def create(self, *, tenant_id: str, endpoint_id: str, ref: str, value: str) -> str: ...
    def rotate(self, secret_arn: str, value: str) -> None: ...
    def delete(self, *, tenant_id: str, secret_arn: str, name: str) -> None: ...
    def name(self, tenant_id: str, endpoint_id: str, ref: str) -> str: ...


class SecretReaderPort(Protocol):
    def material(self, secret: EndpointSecret, now: int) -> SecretMaterial: ...


class DeliveryLog(Protocol):
    def list(
        self, tenant_id: str, endpoint_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]: ...
    def find(self, tenant_id: str, endpoint_id: str, delivery_id: str) -> dict[str, Any] | None: ...
    def record_replay(
        self,
        *,
        tenant_id: str,
        endpoint_id: str,
        delivery_id: str,
        execution_id: str | None,
        replay_of: str,
        body: BodyRef,
        now: int,
        ttl_at: int,
    ) -> None:
        """Write the replay to the delivery log so it shows up (and its run status can)."""


class BodyReader(Protocol):
    def get(self, key: str) -> tuple[bytes, str]: ...


class PublisherPort(Protocol):
    def publish(self, detail: dict[str, Any]) -> None: ...


AuditPublisher = Callable[[str, dict[str, Any]], None]


# ---------------------------------------------------------------------------
# View
# ---------------------------------------------------------------------------


def _stored_allowlist(auth: AuthPolicy) -> list[str] | None:
    """The CIDRs of the policy's ``ip_allowlist`` verifier, if it has one."""
    for spec in auth.verifiers:
        if spec.type == "ip_allowlist":
            return list(spec.config.get("cidrs") or []) or None
    return None


def endpoint_view(endpoint: Endpoint, base_url: str, *, now: int | None = None) -> dict[str, Any]:
    """The API representation. Never includes a secret value or ARN.

    ``expired`` is derived here rather than left to the client's clock: the ingress
    refuses an expired endpoint (404), so a UI never shows an expired endpoint as
    *Active — accepting requests* while the ingress refuses every request to it.
    """
    current = int(time.time()) if now is None else now
    expired = endpoint.expires_at is not None and endpoint.expires_at <= current
    return {
        "endpointId": endpoint.endpoint_id,
        "url": f"{base_url.rstrip('/')}/hooks/{endpoint.endpoint_id}" if base_url else "",
        "kind": endpoint.kind.value,
        "status": endpoint.status.value,
        "target": endpoint.target.model_dump(by_alias=True, exclude_none=True),
        "auth": endpoint.auth.model_dump(mode="json"),
        "secrets": [
            {
                "ref": s.ref,
                "rotating": bool(s.previous_valid_until),
                "previousValidUntil": s.previous_valid_until,
            }
            for s in endpoint.secrets
        ],
        "mapping": endpoint.mapping.model_dump(by_alias=True),
        "description": endpoint.description,
        "configVersion": endpoint.config_version,
        "expiresAt": endpoint.expires_at,
        "expired": expired,
        "profileContext": endpoint.profile_context.present(),
    }


@dataclass
class Created:
    endpoint: Endpoint
    #: ref → value for generated secrets. Returned once; never stored outside SM.
    revealed: dict[str, str] = field(default_factory=dict)
    existing: bool = False


# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------


class ManagementService:
    def __init__(
        self,
        *,
        endpoints: EndpointRepository,
        settings: SettingsRepository,
        secret_writer: SecretWriter,
        secret_reader: SecretReaderPort,
        deliveries: DeliveryLog,
        bodies: BodyReader,
        publisher: PublisherPort,
        platform: PlatformWebhookLimits,
        audit: AuditPublisher | None = None,
        generate: Callable[[str], str] | None = None,
        clock: Callable[[], float] = time.time,
        connector_rules: ConnectorEndpointRules | None = None,
    ) -> None:
        self._endpoints = endpoints
        self._settings = settings
        self._secret_writer = secret_writer
        self._secret_reader = secret_reader
        self._deliveries = deliveries
        self._bodies = bodies
        self._publisher = publisher
        self._platform = platform
        self._audit = audit or (lambda _type, _detail: None)
        self._generate = generate or generate_secret
        self._clock = clock
        self._connector_rules = connector_rules

    # --- helpers -------------------------------------------------------------------

    def _now(self) -> int:
        return int(self._clock())

    def _require(self, tenant_id: str, endpoint_id: str) -> Endpoint:
        if not ids.is_endpoint_id(endpoint_id):
            raise ManagementError(404, "not_found", "webhook endpoint not found")
        endpoint = self._endpoints.get_for_tenant(tenant_id, endpoint_id)
        if endpoint is None or endpoint.status is EndpointStatus.REVOKED:
            raise ManagementError(404, "not_found", "webhook endpoint not found")
        return endpoint

    def _require_user_managed(self, tenant_id: str, endpoint_id: str) -> Endpoint:
        """An endpoint the generic routes may change: never a connector's."""
        endpoint = self._require(tenant_id, endpoint_id)
        if endpoint.kind is EndpointKind.CONNECTOR:
            raise ManagementError(
                409,
                "endpoint_managed_by_connector",
                "this endpoint belongs to a connector; change the connector instead",
            )
        return endpoint

    def _check(self, endpoint: Endpoint, tenant: TenantWebhookSettings) -> None:
        try:
            compile_mapping(endpoint.mapping)
        except MappingError as exc:
            raise ManagementError(422, exc.code, str(exc)) from exc
        try:
            validate_policy_for_save(endpoint, self._platform, tenant)
        except PolicyNotPermitted as exc:
            raise ManagementError(422, exc.code, str(exc)) from exc
        if endpoint.kind is EndpointKind.TRIGGER and not (
            endpoint.target.pipeline_id and endpoint.target.trigger_instance_id
        ):
            raise ManagementError(
                422, "target_invalid", "a trigger endpoint needs pipelineId and triggerInstanceId"
            )

    def _secret_value(self, spec: SecretSpec) -> tuple[str, bool]:
        if spec.value is not None:
            return spec.value, False
        return self._generate(spec.generate or "token"), True

    def _write_secrets(
        self, tenant_id: str, endpoint_id: str, specs: list[SecretSpec]
    ) -> tuple[list[EndpointSecret], dict[str, str]]:
        created: list[EndpointSecret] = []
        revealed: dict[str, str] = {}
        for spec in specs:
            value, generated = self._secret_value(spec)
            arn = self._secret_writer.create(
                tenant_id=tenant_id, endpoint_id=endpoint_id, ref=spec.ref, value=value
            )
            created.append(EndpointSecret(ref=spec.ref, secret_arn=arn))
            if generated:
                revealed[spec.ref] = value
        return created, revealed

    # --- endpoints -----------------------------------------------------------------

    def create(self, tenant_id: str, user_id: str, request: CreateEndpoint) -> Created:
        if request.kind in RESERVED_KINDS:
            # A callback is minted by POST /webhooks/callbacks (event-source and TTL
            # rules), a connector endpoint only by the connectors service: the ingress
            # trusts that record's queue, secret and policy.
            raise ManagementError(
                422, "kind_reserved", f"'{request.kind.value}' endpoints are platform-managed"
            )
        if request.target.queue_url is not None:
            raise ManagementError(422, "target_invalid", "queueUrl is platform-managed")
        tenant = self._settings.tenant(tenant_id)
        if not (self._platform.enabled and tenant.enabled):
            raise ManagementError(403, "webhooks_disabled", "webhooks are disabled for this tenant")

        if request.kind is EndpointKind.TRIGGER and request.target.pipeline_id:
            # One endpoint per webhook-trigger node: re-adding the node (or a retried
            # create from the canvas) returns the endpoint it already has.
            for existing in self._endpoints.by_pipeline(tenant_id, request.target.pipeline_id):
                if (
                    existing.target.trigger_instance_id == request.target.trigger_instance_id
                    and existing.status is not EndpointStatus.REVOKED
                ):
                    return Created(endpoint=existing, existing=True)

        if self._endpoints.count_for_tenant(tenant_id) >= tenant.max_endpoints:
            raise ManagementError(409, "endpoint_limit", "the tenant's endpoint limit is reached")
        if len({s.ref for s in request.secrets}) != len(request.secrets):
            raise ManagementError(422, "secret_ref_duplicate", "secret refs must be unique")

        endpoint_id = ids.new_endpoint_id()
        placeholder = [EndpointSecret(ref=s.ref, secret_arn="pending") for s in request.secrets]
        status = (
            EndpointStatus.INACTIVE
            if request.kind is EndpointKind.TRIGGER
            else EndpointStatus.ACTIVE
        )
        draft = Endpoint(
            endpoint_id=endpoint_id,
            tenant_id=tenant_id,
            kind=request.kind,
            status=status,
            target=request.target,
            auth=request.auth,
            secrets=placeholder,
            mapping=request.mapping,
            description=request.description,
        )
        self._check(draft, tenant)

        secrets, revealed = self._write_secrets(tenant_id, endpoint_id, request.secrets)
        endpoint = draft.model_copy(update={"secrets": secrets})
        self._endpoints.put(endpoint)
        self._audit(
            "WebhookEndpointCreated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "kind": endpoint.kind.value,
                "actor": user_id,
                **endpoint.target.model_dump(exclude_none=True),
            },
        )
        return Created(endpoint=endpoint, revealed=revealed)

    def create_callback(self, tenant_id: str, actor: str, request: CreateCallback) -> Created:
        """Mint a callback endpoint for one parked async job.

        The endpoint id IS the capability: unguessable, single-use (every delivery
        collides on one dedupe key, so a retry gets the original answer and nothing
        else is accepted), and expiring with the job. Its policy is system-assigned,
        so the tenant's URL-only setting does not apply; ``signed`` adds a Standard
        Webhooks signature for senders that can sign.
        """
        tenant = self._settings.tenant(tenant_id)
        if not (self._platform.enabled and tenant.enabled):
            raise ManagementError(403, "webhooks_disabled", "webhooks are disabled for this tenant")
        if request.event_source not in CALLBACK_EVENT_SOURCES:
            raise ManagementError(
                422,
                "event_source_not_allowed",
                f"callbacks resume only {sorted(CALLBACK_EVENT_SOURCES)}",
            )
        endpoint_id = ids.new_endpoint_id()
        verifiers = [VerifierSpec(type="url_secret", config={"acknowledged": True})]
        secret_specs: list[SecretSpec] = []
        if request.signed:
            verifiers = [VerifierSpec(type="standard_webhooks", config={"secretRef": "signing"})]
            secret_specs = [SecretSpec(ref="signing", generate="standard_webhooks")]
        elif request.provider_verifier == "fal":
            config = (
                {"expectedUserId": request.expected_user_id} if request.expected_user_id else {}
            )
            verifiers = [VerifierSpec(type="fal", config=config)]
        secrets, revealed = self._write_secrets(tenant_id, endpoint_id, secret_specs)
        endpoint = Endpoint(
            endpoint_id=endpoint_id,
            tenant_id=tenant_id,
            kind=EndpointKind.CALLBACK,
            status=EndpointStatus.ACTIVE,
            target=EndpointTarget(event_source=request.event_source, job_id=request.job_id),
            auth=AuthPolicy(verifiers=verifiers),
            secrets=secrets,
            mapping=EndpointMapping(
                params=dict(_SENDER_CALLBACK_FIELDS.get(request.provider or "", _CALLBACK_FIELDS))
            ),
            single_use=True,
            expires_at=self._now() + request.expires_in_seconds,
            description=request.description,
        )
        self._endpoints.put(endpoint)
        self._audit(
            "WebhookCallbackCreated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "actor": actor,
                "event_source": request.event_source,
                "job_id": request.job_id,
            },
        )
        return Created(endpoint=endpoint, revealed=revealed)

    def get(self, tenant_id: str, endpoint_id: str) -> Endpoint:
        return self._require(tenant_id, endpoint_id)

    def list(
        self,
        tenant_id: str,
        *,
        kind: str | None = None,
        pipeline_id: str | None = None,
        trigger_instance_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[Endpoint], str | None]:
        if pipeline_id:
            items = [
                e
                for e in self._endpoints.by_pipeline(tenant_id, pipeline_id)
                if e.status is not EndpointStatus.REVOKED
                and (not trigger_instance_id or e.target.trigger_instance_id == trigger_instance_id)
            ]
            return items, None
        items, next_cursor = self._endpoints.list_for_tenant(
            tenant_id, kind=kind, limit=limit, cursor=cursor
        )
        return [e for e in items if e.status is not EndpointStatus.REVOKED], next_cursor

    def update(
        self, tenant_id: str, user_id: str, endpoint_id: str, request: UpdateEndpoint
    ) -> Created:
        endpoint = self._require_user_managed(tenant_id, endpoint_id)
        tenant = self._settings.tenant(tenant_id)
        changes: dict[str, Any] = {"config_version": endpoint.config_version + 1}
        if request.auth is not None:
            changes["auth"] = request.auth
        if request.mapping is not None:
            changes["mapping"] = request.mapping
        if request.description is not None:
            changes["description"] = request.description
        if request.status is not None:
            changes["status"] = self._user_status(endpoint, request.status)

        kept = [s for s in endpoint.secrets if s.ref not in set(request.remove_secrets)]
        removed = [s for s in endpoint.secrets if s.ref in set(request.remove_secrets)]
        existing_refs = {s.ref for s in kept}
        if any(spec.ref in existing_refs for spec in request.add_secrets):
            raise ManagementError(422, "secret_ref_exists", "use rotate to replace a secret")
        if len(kept) + len(request.add_secrets) > MAX_SECRETS_PER_ENDPOINT:
            raise ManagementError(422, "secret_limit", "too many secrets on one endpoint")
        placeholders = [
            EndpointSecret(ref=s.ref, secret_arn="pending") for s in request.add_secrets
        ]
        candidate = endpoint.model_copy(update={**changes, "secrets": kept + placeholders})
        self._check(candidate, tenant)

        added, revealed = self._write_secrets(tenant_id, endpoint_id, request.add_secrets)
        updated = candidate.model_copy(update={"secrets": kept + added})
        self._endpoints.put(updated)
        for secret in removed:
            self._secret_writer.delete(
                tenant_id=tenant_id,
                secret_arn=secret.secret_arn,
                name=self._secret_writer.name(tenant_id, endpoint_id, secret.ref),
            )
        self._audit(
            "WebhookEndpointUpdated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "actor": user_id,
                "fields": sorted(
                    k for k in request.model_dump(exclude_none=True, exclude_defaults=True)
                ),
            },
        )
        return Created(endpoint=updated, revealed=revealed)

    @staticmethod
    def _user_status(endpoint: Endpoint, wanted: str) -> EndpointStatus:
        if wanted == "disabled":
            return EndpointStatus.DISABLED
        # Re-enabling hands control back to the lifecycle: a trigger endpoint whose
        # pipeline is not deployed goes back to inactive, not straight to active.
        if endpoint.status is EndpointStatus.DISABLED:
            return (
                EndpointStatus.INACTIVE
                if endpoint.kind is EndpointKind.TRIGGER
                else EndpointStatus.ACTIVE
            )
        return endpoint.status

    def rotate(
        self,
        tenant_id: str,
        user_id: str,
        endpoint_id: str,
        *,
        ref: str,
        grace_seconds: int,
        value: str | None = None,
    ) -> Created:
        endpoint = self._require_user_managed(tenant_id, endpoint_id)
        secret = endpoint.secret(ref)
        if secret is None:
            raise ManagementError(404, "secret_not_found", f"no secret '{ref}' on this endpoint")
        if not MIN_GRACE_SECONDS <= grace_seconds <= MAX_GRACE_SECONDS:
            raise ManagementError(
                422,
                "grace_invalid",
                f"graceSeconds must be between {MIN_GRACE_SECONDS} and {MAX_GRACE_SECONDS}",
            )
        kind = self._generation_kind(endpoint, ref)
        new_value = value if value is not None else self._generate(kind)
        if value is not None and len(value) < 16:
            raise ManagementError(422, "secret_too_short", "a secret must be at least 16 chars")
        self._secret_writer.rotate(secret.secret_arn, new_value)
        rotated = endpoint.model_copy(
            update={
                "secrets": [
                    s.model_copy(update={"previous_valid_until": self._now() + grace_seconds})
                    if s.ref == ref
                    else s
                    for s in endpoint.secrets
                ],
                "config_version": endpoint.config_version + 1,
            }
        )
        self._endpoints.put(rotated)
        self._audit(
            "WebhookSecretRotated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "ref": ref,
                "actor": user_id,
                "grace_seconds": grace_seconds,
            },
        )
        return Created(endpoint=rotated, revealed={} if value is not None else {ref: new_value})

    @staticmethod
    def _generation_kind(endpoint: Endpoint, ref: str) -> str:
        for spec in endpoint.auth.verifiers:
            if (spec.config.get("secretRef") or spec.config.get("secret_ref")) == ref:
                return "standard_webhooks" if spec.type == "standard_webhooks" else "token"
        return "token"

    def revoke(self, tenant_id: str, user_id: str, endpoint_id: str) -> None:
        endpoint = self._require_user_managed(tenant_id, endpoint_id)
        self._revoke(endpoint, actor=user_id)

    def _revoke(self, endpoint: Endpoint, *, actor: str, delete_secrets: bool = True) -> None:
        self._endpoints.put(
            endpoint.model_copy(
                update={
                    "status": EndpointStatus.REVOKED,
                    "secrets": [],
                    "config_version": endpoint.config_version + 1,
                }
            )
        )
        for secret in endpoint.secrets if delete_secrets else ():
            self._secret_writer.delete(
                tenant_id=endpoint.tenant_id,
                secret_arn=secret.secret_arn,
                name=self._secret_writer.name(endpoint.tenant_id, endpoint.endpoint_id, secret.ref),
            )
        self._audit(
            "WebhookEndpointRevoked",
            {"tenant_id": endpoint.tenant_id, "endpoint_id": endpoint.endpoint_id, "actor": actor},
        )

    # --- connector endpoints (connectors service only) -------------------------------

    @staticmethod
    def _profile_context(
        profile: ConnectorProfile,
        requested: ProfileContextRequest | None,
        stored: ProfileContext | None = None,
    ) -> ProfileContext:
        """The stored context with the request's fields laid over it."""
        sent = requested.model_dump(exclude_none=True) if requested is not None else {}
        unsupported = sorted(set(sent) - set(profile.context_fields))
        if unsupported:
            raise ManagementError(
                422,
                "profile_context_unsupported",
                f"a {profile.name} endpoint takes no {', '.join(unsupported)}",
            )
        base = stored.present() if stored is not None else {}
        return ProfileContext.model_validate({**base, **sent})

    def _connector_policy(
        self,
        ip_allowlist: list[str] | None,
        profile: ConnectorProfile = PROFILES[DEFAULT_PROFILE],
        context: ProfileContext | None = None,
    ) -> AuthPolicy:
        if ip_allowlist and not profile.ip_allowlist:
            raise ManagementError(
                422,
                "ip_allowlist_unsupported",
                f"a {profile.name} endpoint has no source allowlist",
            )
        policy = profile.policy(ip_allowlist, (context or ProfileContext()).present())
        for spec in policy.verifiers:
            try:
                validate_verifier(spec)
            except VerifierConfigError as exc:
                raise ManagementError(422, "cidr_invalid", "invalid CIDR in allowlist") from exc
        return policy

    def create_connector_endpoint(
        self, tenant_id: str, actor: str, request: CreateConnectorEndpoint
    ) -> Created:
        """Mint the endpoint a connector's store webhook posts to.

        Idempotent: a connector has at most one non-revoked endpoint, and a repeat
        returns it. The tenant's webhook settings do not apply (``enabled``,
        ``max_endpoints``, policy limits): the record is platform plumbing.
        """
        rules = self._connector_rules
        if rules is None:
            raise ManagementError(
                503, "connector_endpoints_unavailable", "connector endpoints are not configured"
            )
        if not self._platform.enabled:
            raise ManagementError(403, "webhooks_disabled", "webhooks are disabled")
        profile = PROFILES.get(request.profile)
        if profile is None:
            raise ManagementError(422, "profile_unknown", "profile is not a known connector type")
        if request.queue_url != rules.queue_url(request.connector_id):
            raise ManagementError(422, "target_invalid", "queueUrl is not the connector's queue")
        if bool(profile.secrets) != (request.secret_arn is not None) or (
            request.secret_arn is not None
            and not rules.secret_arn_matches(
                request.secret_arn,
                tenant_id=tenant_id,
                connector_id=request.connector_id,
                profile=profile,
            )
        ):
            raise ManagementError(422, "secret_invalid", "secretArn is not the connector's key")

        for existing in self._endpoints.by_connector(tenant_id, request.connector_id):
            if existing.status is not EndpointStatus.REVOKED:
                if existing.connector_profile != profile.name:
                    raise ManagementError(
                        409, "profile_mismatch", "the connector's endpoint has another profile"
                    )
                return Created(endpoint=existing, existing=True)

        context = self._profile_context(profile, request.profile_context)
        auth = self._connector_policy(request.ip_allowlist, profile, context)

        endpoint = Endpoint(
            endpoint_id=ids.new_endpoint_id(),
            tenant_id=tenant_id,
            kind=EndpointKind.CONNECTOR,
            status=EndpointStatus.ACTIVE,
            target=EndpointTarget(connector_id=request.connector_id, queue_url=request.queue_url),
            auth=auth,
            secrets=[
                EndpointSecret(
                    ref=secret.ref,
                    secret_arn=str(request.secret_arn),
                    grace_in_secret=secret.grace_in_secret,
                    field=secret.field,
                )
                for secret in profile.secrets
            ],
            mapping=profile.mapping,
            connector_profile=profile.name,
            profile_context=context,
            rate_per_second=self._platform.connector_rate_per_endpoint_rps,
            max_body_bytes=self._platform.connector_max_body_bytes,
            description=f"{profile.description} for connector {request.connector_id}",
        )
        try:
            compile_mapping(endpoint.mapping)
        except MappingError as exc:  # pragma: no cover - the mapping is a constant
            raise ManagementError(422, exc.code, str(exc)) from exc
        self._endpoints.put(endpoint)
        self._audit(
            "WebhookEndpointCreated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint.endpoint_id,
                "kind": endpoint.kind.value,
                "actor": actor,
                "connector_id": request.connector_id,
            },
        )
        return Created(endpoint=endpoint)

    def _require_connector(self, tenant_id: str, endpoint_id: str) -> Endpoint:
        endpoint = self._require(tenant_id, endpoint_id)
        if endpoint.kind is not EndpointKind.CONNECTOR:
            raise ManagementError(404, "not_found", "connector endpoint not found")
        return endpoint

    def update_connector_endpoint(
        self, tenant_id: str, actor: str, endpoint_id: str, request: UpdateConnectorEndpoint
    ) -> Created:
        endpoint = self._require_connector(tenant_id, endpoint_id)
        changes: dict[str, Any] = {"config_version": endpoint.config_version + 1}
        if request.status is not None:
            changes["status"] = EndpointStatus(request.status)
        if request.ip_allowlist is not None or request.profile_context is not None:
            profile = PROFILES.get(endpoint.connector_profile)
            if profile is None:
                raise ManagementError(422, "profile_unknown", "the endpoint's profile is unknown")
            context = self._profile_context(
                profile, request.profile_context, endpoint.profile_context
            )
            allowlist = (
                request.ip_allowlist
                if request.ip_allowlist is not None
                else _stored_allowlist(endpoint.auth)
            )
            changes["auth"] = self._connector_policy(allowlist, profile, context)
            changes["profile_context"] = context
        updated = endpoint.model_copy(update=changes)
        self._endpoints.put(updated)
        self._audit(
            "WebhookEndpointUpdated",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "actor": actor,
                "fields": sorted(request.model_dump(exclude_none=True)),
            },
        )
        return Created(endpoint=updated)

    def delete_connector_endpoint(self, tenant_id: str, actor: str, endpoint_id: str) -> None:
        """Revoke (tombstone) a connector endpoint. Its key secret is the connector's
        own resource, created and deleted by the connectors provisioner, so it stays."""
        endpoint = self._require_connector(tenant_id, endpoint_id)
        self._revoke(endpoint, actor=actor, delete_secrets=False)

    # --- test console ----------------------------------------------------------------

    def test(
        self,
        tenant_id: str,
        endpoint_id: str,
        *,
        headers: dict[str, str],
        body: bytes,
        source_ip: str,
        skip_auth: bool = False,
    ) -> dict[str, Any]:
        """Dry run: verify (unless ``skip_auth``) and map a sample. Publishes nothing."""
        endpoint = self._require_user_managed(tenant_id, endpoint_id)
        now = self._now()
        result: dict[str, Any] = {"auth": None, "mapping": None}
        if not skip_auth:
            request = InboundRequest(
                headers=headers, body=body, source_ip=source_ip, now=now, endpoint_id=endpoint_id
            )

            def resolve(ref: str) -> SecretMaterial:
                secret = endpoint.secret(ref)
                if secret is None:
                    raise KeyError(ref)
                return self._secret_reader.material(secret, now)

            verdict = evaluate_policy(endpoint.auth, request, resolve)
            result["auth"] = {
                "ok": verdict.ok,
                "code": verdict.code,
                "verifiers": [
                    {"type": r.verifier, "ok": r.ok, "code": r.code} for r in verdict.results
                ],
            }
        content_type = next(
            (v for k, v in headers.items() if k.lower() == "content-type"), "application/json"
        )
        try:
            mapped = apply_mapping(endpoint.mapping, body, content_type)
        except MappingError as exc:
            result["mapping"] = {"ok": False, "code": exc.code, "message": str(exc)}
            return result
        preview = build_webhook_received(
            endpoint=endpoint,
            delivery_id="dlv_preview",
            received_at=datetime.now(UTC).isoformat(),
            mapped=mapped,
            body=_PREVIEW_BODY,
            sender_delivery_id=None,
            sender_principal=None,
            execution_name=None,
        )
        result["mapping"] = {
            "ok": True,
            "fields": mapped.params,
            "envelope": preview.get("envelope"),
        }
        return result

    # --- deliveries --------------------------------------------------------------------

    def deliveries(
        self, tenant_id: str, endpoint_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[dict[str, Any]], str | None]:
        self._require(tenant_id, endpoint_id)
        return self._deliveries.list(tenant_id, endpoint_id, limit=limit, cursor=cursor)

    def replay(
        self, tenant_id: str, user_id: str, endpoint_id: str, delivery_id: str
    ) -> dict[str, Any]:
        """Re-publish a stored delivery as a NEW delivery (new ids, new run)."""
        endpoint = self._require(tenant_id, endpoint_id)
        if endpoint.status is not EndpointStatus.ACTIVE:
            raise ManagementError(409, "endpoint_not_active", "only an active endpoint replays")
        original = self._deliveries.find(tenant_id, endpoint_id, delivery_id)
        if not original or not original.get("bodyKey"):
            raise ManagementError(404, "delivery_not_found", "delivery not found or has no body")
        if not str(original["bodyKey"]).startswith(f"webhooks/{tenant_id}/{endpoint_id}/"):
            raise ManagementError(404, "delivery_not_found", "delivery not found or has no body")
        body, content_type = self._bodies.get(original["bodyKey"])
        try:
            mapped = apply_mapping(endpoint.mapping, body, content_type)
        except MappingError as exc:
            raise ManagementError(422, exc.code, str(exc)) from exc
        new_delivery = ids.new_delivery_id()
        execution_name = (
            ids.execution_name(
                endpoint.target.pipeline_id, endpoint.endpoint_id, f"replay:{new_delivery}"
            )
            if endpoint.kind is EndpointKind.TRIGGER and endpoint.target.pipeline_id
            else None
        )
        body_ref = BodyRef(
            bucket=original.get("bodyBucket", ""),
            key=original["bodyKey"],
            content_type=content_type,
            size=len(body),
            sha256=original.get("bodySha256", ""),
        )
        detail = build_webhook_received(
            endpoint=endpoint,
            delivery_id=new_delivery,
            received_at=datetime.now(UTC).isoformat(),
            mapped=mapped,
            body=body_ref,
            sender_delivery_id=None,
            sender_principal=None,
            execution_name=execution_name,
        )
        detail["replay_of"] = delivery_id
        self._publisher.publish(detail)
        # Logged like any other accepted delivery: the operator who replayed it looks
        # for it in Recent deliveries, and ExecutionStarted / TriggerRejected find the
        # run through the same pointer the ingress writes.
        now = self._now()
        tenant = self._settings.tenant(tenant_id)
        retention = tenant.delivery_retention_days or self._platform.delivery_retention_days
        self._deliveries.record_replay(
            tenant_id=tenant_id,
            endpoint_id=endpoint_id,
            delivery_id=new_delivery,
            execution_id=execution_name,
            replay_of=delivery_id,
            body=body_ref,
            now=now,
            ttl_at=now + retention * 86400,
        )
        self._audit(
            "WebhookDeliveryReplayed",
            {
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "actor": user_id,
                "replay_of": delivery_id,
                "delivery_id": new_delivery,
            },
        )
        response = {"deliveryId": new_delivery, "replayOf": delivery_id}
        if execution_name:
            response["executionId"] = execution_name
        return response

    # --- settings -----------------------------------------------------------------------

    def get_settings(self, tenant_id: str) -> TenantWebhookSettings:
        return self._settings.tenant(tenant_id)

    def put_settings(
        self, tenant_id: str, user_id: str, settings: TenantWebhookSettings
    ) -> TenantWebhookSettings:
        if settings.allow_url_secret_auth and not self._platform.allow_url_secret_auth:
            raise ManagementError(
                422, "url_secret_not_allowed", "URL-only authentication is disabled platform-wide"
            )
        if settings.allowed_verifiers is not None:
            unknown = settings.allowed_verifiers - self._platform.allowed_verifiers
            if unknown:
                raise ManagementError(
                    422, "verifier_not_allowed", f"not allowed platform-wide: {sorted(unknown)}"
                )
        if settings.default_ip_allowlist:
            try:
                validate_verifier(
                    VerifierSpec(
                        type="ip_allowlist", config={"cidrs": settings.default_ip_allowlist}
                    )
                )
            except VerifierConfigError as exc:
                raise ManagementError(422, "cidr_invalid", "invalid CIDR in allowlist") from exc
        self._settings.put(tenant_id, settings)
        self._audit(
            "WebhookSettingsUpdated",
            {
                "tenant_id": tenant_id,
                "actor": user_id,
                "settings": settings.model_dump(mode="json"),
            },
        )
        return settings

    # --- lifecycle (pipeline events) -------------------------------------------------------

    def on_pipeline_deployed(
        self, tenant_id: str, pipeline_id: str, instance_ids: list[str], *, active: bool
    ) -> list[str]:
        """Activate this deploy's webhook triggers; deactivate the pipeline's others."""
        changed: list[str] = []
        live = set(instance_ids)
        for endpoint in self._endpoints.by_pipeline(tenant_id, pipeline_id):
            if endpoint.kind is not EndpointKind.TRIGGER or endpoint.status in (
                EndpointStatus.REVOKED,
                EndpointStatus.DISABLED,
            ):
                continue
            if endpoint.target.trigger_instance_id in live:
                wanted = EndpointStatus.ACTIVE if active else EndpointStatus.PAUSED
            else:
                wanted = EndpointStatus.INACTIVE
            if endpoint.status is not wanted:
                self._endpoints.put(endpoint.model_copy(update={"status": wanted}))
                changed.append(endpoint.endpoint_id)
        return changed

    def on_pipeline_toggled(self, tenant_id: str, pipeline_id: str, *, active: bool) -> list[str]:
        changed: list[str] = []
        source, target = (
            (EndpointStatus.PAUSED, EndpointStatus.ACTIVE)
            if active
            else (EndpointStatus.ACTIVE, EndpointStatus.PAUSED)
        )
        for endpoint in self._endpoints.by_pipeline(tenant_id, pipeline_id):
            if endpoint.kind is EndpointKind.TRIGGER and endpoint.status is source:
                self._endpoints.put(endpoint.model_copy(update={"status": target}))
                changed.append(endpoint.endpoint_id)
        return changed

    def on_pipeline_deleted(self, tenant_id: str, pipeline_id: str) -> list[str]:
        changed: list[str] = []
        for endpoint in self._endpoints.by_pipeline(tenant_id, pipeline_id):
            if endpoint.status is not EndpointStatus.REVOKED:
                self._revoke(endpoint, actor="system:pipeline-deleted")
                changed.append(endpoint.endpoint_id)
        return changed
