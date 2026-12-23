"""Webhooks domain models — pure Python, no AWS imports."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

from shared_utilities.webhooks.verifiers import AuthPolicy

__all__ = [
    "LEGACY_CONNECTOR_PROFILE",
    "BodyRef",
    "Endpoint",
    "EndpointKind",
    "EndpointMapping",
    "EndpointSecret",
    "EndpointStatus",
    "EndpointTarget",
    "PlatformWebhookLimits",
    "ProfileContext",
    "TenantWebhookSettings",
]


#: The profile of a connector endpoint stored before profiles existed (the field is absent
#: on the record) and of a create request that names none. The one place the shared
#: webhook code holds a profile name; ``connector_profiles`` checks it names a profile.
LEGACY_CONNECTOR_PROFILE = "tams"


class EndpointKind(StrEnum):
    """What an endpoint feeds. Decides which consumer's rule matches its events."""

    TRIGGER = "trigger"
    PROVIDER = "provider"
    CALLBACK = "callback"
    CONNECTOR = "connector"


class EndpointStatus(StrEnum):
    #: Minted (e.g. node added to a draft) but its target is not live yet → 503.
    INACTIVE = "inactive"
    ACTIVE = "active"
    #: Turned off by a user → 503, no Retry-After.
    DISABLED = "disabled"
    #: Target paused (pipeline disabled) → 503 with Retry-After.
    PAUSED = "paused"
    #: Deleted. A tombstone: the id is never reused → 404.
    REVOKED = "revoked"


class _Model(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, populate_by_name=True, alias_generator=to_camel
    )


class EndpointTarget(_Model):
    """Where an endpoint's events go. Stamped onto every event from the record."""

    pipeline_id: str | None = None
    trigger_instance_id: str | None = None
    #: Provider endpoints: the integration the provider account belongs to.
    integration_id: str | None = None
    #: Callback endpoints: the pending async job they resume.
    event_source: str | None = None
    job_id: str | None = None
    connector_id: str | None = None
    #: Connector endpoints: the connector's own hooks FIFO queue. Written only by the
    #: connectors service's create route (validated there); the ingress sends to it and
    #: to nothing a request names.
    queue_url: str | None = Field(default=None, max_length=512)


class ProfileContext(_Model):
    """Per-endpoint values a connector profile builds its policy from.

    Written only by the connectors service's create and update routes. Holds no secret:
    the audience is the endpoint's own address and the sender is a service account name.
    A profile names the fields it needs (``ConnectorProfile.context_fields``).
    """

    #: The ``aud`` a sender's signed token must carry (the endpoint address).
    audience: str | None = Field(default=None, min_length=1, max_length=512)
    #: The identity that must have signed the token (a service account email).
    sender: str | None = Field(default=None, min_length=1, max_length=320)

    def present(self) -> dict[str, str]:
        """The fields that are set, by name."""
        return {k: v for k, v in (("audience", self.audience), ("sender", self.sender)) if v}


class EndpointSecret(_Model):
    """A secret an endpoint's policy references, resolved when the policy is saved.

    ``ref`` is the Integration id named in a verifier's ``secretRef``. Only the ARN and
    rotation window are stored — never the value.
    """

    ref: str = Field(min_length=1)
    secret_arn: str = Field(min_length=1)
    #: Epoch seconds. Until then the secret's ``AWSPREVIOUS`` version is also accepted.
    previous_valid_until: int | None = None
    #: The grace for ``AWSPREVIOUS`` lives in the secret's own ``AWSCURRENT`` document
    #: (``{"value", "previousValidUntil"}``), never on this record, so a new key and the
    #: old key's grace are written in one ``PutSecretValue`` and read in one refresh.
    #: System-assigned on connector endpoints only (connector rotation is worker-owned).
    grace_in_secret: bool = False
    #: Names the JSON field of the secret this ref reads, for a secret that holds several
    #: values (a profile may keep two signing keys in one integration secret).
    #: ``None`` reads the first of the usual value fields. A field that is absent or empty
    #: reads as no secret, so the verifier that needs it fails closed.
    field: str | None = Field(default=None, pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")


#: Mapped field names become ``params.<name>`` and EventBridge filter keys.
_FIELD_NAME = r"^[A-Za-z_][A-Za-z0-9_]{0,63}$"
#: Envelope keys an external body must never be able to set (async_job_router.boundary).
RESERVED_PARAM_NAMES = frozenset(
    {
        "taskToken",
        "task_token",
        "payload_uri",
        "context",
        "nodes",
        "source_instance_id",
        "source_handle",
        "artifacts",
        "correlation_id",
        "tenant_id",
        "tenantId",
    }
)


class EndpointMapping(_Model):
    """JMESPath expressions evaluated over the parsed JSON body."""

    params: dict[str, str] = Field(default_factory=dict, max_length=32)
    #: Yields a string or list of strings — the subject asset id(s).
    subject: str | None = Field(default=None, max_length=512)
    #: Yields a string — becomes ``params.source_location``. Never a subject.
    location: str | None = Field(default=None, max_length=512)

    @field_validator("params")
    @classmethod
    def _names(cls, value: dict[str, str]) -> dict[str, str]:
        for name, expression in value.items():
            if not re.match(_FIELD_NAME, name):
                raise ValueError(f"mapped field name {name!r} is not an identifier")
            if name in RESERVED_PARAM_NAMES or name == "source_location":
                raise ValueError(f"mapped field name {name!r} is reserved")
            if not expression or len(expression) > 512:
                raise ValueError(f"mapping for {name!r} must be 1-512 characters")
        return value


class Endpoint(_Model):
    """The full endpoint record (tenant-partitioned config)."""

    endpoint_id: str
    tenant_id: str
    kind: EndpointKind
    status: EndpointStatus
    target: EndpointTarget
    auth: AuthPolicy
    secrets: list[EndpointSecret] = Field(default_factory=list)
    mapping: EndpointMapping = Field(default_factory=EndpointMapping)
    #: Callback endpoints are single-use and expire with their job.
    single_use: bool = False
    expires_at: int | None = None
    description: str = Field(default="", max_length=500)
    config_version: int = 1
    #: System-assigned per-endpoint limits (connector endpoints). ``None`` means the
    #: platform's defaults for the endpoint's kind.
    rate_per_second: int | None = Field(default=None, ge=1)
    max_body_bytes: int | None = Field(default=None, ge=1024)
    #: Connector endpoints: which connector type's profile (``connector_profiles``) shapes
    #: the policy, the mapping and the message. A record written before profiles existed
    #: has none stored and reads as :data:`LEGACY_CONNECTOR_PROFILE`.
    connector_profile: str = Field(default=LEGACY_CONNECTOR_PROFILE, min_length=1, max_length=32)
    #: Connector endpoints: the values the profile's policy is built from
    #: (:class:`ProfileContext`). Empty for a profile that needs none.
    profile_context: ProfileContext = Field(default_factory=ProfileContext)

    def secret(self, ref: str) -> EndpointSecret | None:
        return next((s for s in self.secrets if s.ref == ref), None)

    def to_item(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_item(cls, item: dict[str, Any]) -> Endpoint:
        return cls.model_validate(item)


class PlatformWebhookLimits(_Model):
    """The deployment-wide ceiling (deploy config ``webhooks:``)."""

    enabled: bool = True
    allow_url_secret_auth: bool = False
    allowed_verifiers: frozenset[str] = frozenset(
        {
            "hmac",
            "standard_webhooks",
            "bearer",
            "ip_allowlist",
            "url_secret",
            "jira",
            "github",
            "twelvelabs",
            "fal",
            "jwt",
        }
    )
    max_body_bytes: int = Field(default=1_048_576, ge=1024, le=10 * 1_048_576)
    default_rate_per_endpoint_rps: int = Field(default=10, ge=1)
    default_rate_per_tenant_rps: int = Field(default=100, ge=1)
    delivery_retention_days: int = Field(default=30, ge=1, le=365)
    #: Connector endpoints draw on their own buckets (``E#{endpoint}`` and
    #: ``TC#{tenant}``), never the tenant's general ``T#{tenant}`` bucket, and the
    #: tenant's ``rate_per_*`` overrides do not apply to them.
    connector_rate_per_endpoint_rps: int = Field(default=200, ge=1)
    connector_rate_per_tenant_rps: int = Field(default=400, ge=1)
    connector_max_body_bytes: int = Field(default=65_536, ge=1024, le=10 * 1_048_576)


class TenantWebhookSettings(_Model):
    """Per-tenant settings (tenant-admin managed), bounded by the platform ceiling."""

    enabled: bool = True
    #: ``None`` means "whatever the platform allows".
    allowed_verifiers: frozenset[str] | None = None
    allow_url_secret_auth: bool = False
    require_signature: bool = False
    max_endpoints: int = Field(default=500, ge=0)
    rate_per_endpoint_rps: int | None = Field(default=None, ge=1)
    rate_per_tenant_rps: int | None = Field(default=None, ge=1)
    default_ip_allowlist: list[str] = Field(default_factory=list, max_length=64)
    delivery_retention_days: int | None = Field(default=None, ge=1, le=365)


class BodyRef(_Model):
    """Where the raw body was stored (claim-check)."""

    bucket: str
    key: str
    content_type: str
    size: int
    sha256: str
