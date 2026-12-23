"""Connector endpoint profiles: what a connector TYPE's webhook endpoint looks like.

One profile per connector type that receives webhooks. A profile is the whole difference
between two types' endpoints, so the ingress and the management service hold no type
knowledge: the auth policy recipe, the secrets it reads, the body mapping, the allowed
events and id rules (inside ``build_hint``), and the message ``kind``.

To add a type: write its ``<type>_notification`` module beside :mod:`box_notification`
(``build_hint``, ``build_message``, ``deduplication_id``), add one entry to
:data:`PROFILES`, and register its verifier preset if the sender's scheme is new.
The table is code, not configuration: the connectors service names a profile and
cannot define one.

Pure (no AWS imports).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.webhooks.verifiers import (
    AuthMode,
    AuthPolicy,
    InboundRequest,
    VerifierSpec,
)

from . import azure_notification, box_notification, connector_notification, gcs_notification
from .models import LEGACY_CONNECTOR_PROFILE, EndpointMapping

__all__ = [
    "AZURE_EVENT_GRID",
    "BOX",
    "DEFAULT_PROFILE",
    "GCS_PUBSUB",
    "PROFILES",
    "TAMS",
    "ConnectorProfile",
    "ProfileSecret",
    "profile_for",
]


@dataclass(frozen=True)
class ProfileSecret:
    """One secret ref the profile's policy reads, as stored on the endpoint."""

    ref: str
    #: The JSON field of the secret holding this value; ``None`` for a secret that is one value.
    field: str | None = None
    grace_in_secret: bool = False


@dataclass(frozen=True)
class ConnectorProfile:
    name: str
    #: The ``kind`` of the message the ingress sends.
    kind: str
    mapping: EndpointMapping
    secrets: tuple[ProfileSecret, ...]
    #: The verifier type (registry name, presets expanded) that must have passed for a
    #: delivery to be enqueued, on top of the policy passing.
    proof_verifier: str
    #: ``False`` when the sender's source addresses are not fixed (the policy then has no
    #: ``ip_allowlist`` verifier, and a request asking for one is refused).
    ip_allowlist: bool
    #: Regex of the secret's name below ``{prefix}-{env}/{tenant}/``, for one connector.
    secret_name: Callable[[str], str]
    description: str
    #: ``policy(ip_allowlist, context)``: ``context`` is the endpoint's stored
    #: :class:`~.models.ProfileContext` fields that are set (name -> value).
    policy: Callable[[list[str] | None, Mapping[str, str]], AuthPolicy]
    build_hint: Callable[[bytes, str], Any]
    build_message: Callable[..., dict[str, Any]]
    deduplication_id: Callable[..., str]
    #: The context fields the policy is built from. Every one must be set on the endpoint
    #: for a delivery to be accepted (a missing one refuses every delivery); a request
    #: that sets a field outside this list is refused.
    context_fields: tuple[str, ...] = ()
    #: Optional. ``handshake(request) -> (status, body) | None``: the sender's one-off
    #: subscription check. Called only after the policy and the profile's proof passed; a
    #: non-``None`` answer is returned as is and nothing is queued. May raise
    #: :class:`~.connector_notification.NotificationInvalid` for a malformed handshake.
    handshake: Callable[[InboundRequest], tuple[int, dict[str, Any]] | None] | None = None
    #: Optional. ``group_key(hint) -> str``: the message group is ``{connectorId}:{key}``;
    #: without it, ``{connectorId}`` (one group, one batch at a time).
    group_key: Callable[[Any], str] | None = None


def _tams_policy(ip_allowlist: list[str] | None, context: Mapping[str, str]) -> AuthPolicy:
    del context  # TAMS reads none
    verifiers = [
        VerifierSpec(
            type="bearer",
            config={
                "secretRef": connector_notification.CONNECTOR_SECRET_REF,
                "header": connector_notification.CONNECTOR_KEY_HEADER,
                "scheme": "",
            },
        )
    ]
    if ip_allowlist:
        verifiers.append(VerifierSpec(type="ip_allowlist", config={"cidrs": ip_allowlist}))
    return AuthPolicy(verifiers=verifiers)


def _box_policy(ip_allowlist: list[str] | None, context: Mapping[str, str]) -> AuthPolicy:
    del context  # Box reads none
    del ip_allowlist  # refused before the recipe runs: Box's source addresses are not fixed
    return AuthPolicy(
        mode=AuthMode.ANY,
        verifiers=[
            VerifierSpec(type="box", config={"secretRef": box_notification.BOX_PRIMARY_REF}),
            VerifierSpec(
                type="box_secondary", config={"secretRef": box_notification.BOX_SECONDARY_REF}
            ),
        ],
    )


TAMS = ConnectorProfile(
    name="tams",
    kind="tams.notification",
    mapping=connector_notification.CONNECTOR_HINT_MAPPING,
    secrets=(ProfileSecret(ref=connector_notification.CONNECTOR_SECRET_REF, grace_in_secret=True),),
    proof_verifier="bearer",
    ip_allowlist=True,
    # The connector's own key secret, created by the connectors provisioner.
    secret_name=lambda connector_id: re.escape(f"connector/{connector_id}/webhook-key"),
    description="TAMS store webhook",
    policy=_tams_policy,
    build_hint=connector_notification.build_hint,
    build_message=connector_notification.build_message,
    deduplication_id=connector_notification.deduplication_id,
)

BOX = ConnectorProfile(
    name="box",
    kind=box_notification.BOX_KIND,
    mapping=box_notification.BOX_HINT_MAPPING,
    # Both keys live in the Box Integration's one secret, typed by a person there.
    secrets=(
        ProfileSecret(ref=box_notification.BOX_PRIMARY_REF, field="webhookSigningKeyPrimary"),
        ProfileSecret(ref=box_notification.BOX_SECONDARY_REF, field="webhookSigningKeySecondary"),
    ),
    proof_verifier="hmac",
    ip_allowlist=False,
    # The Integration's secret (``integration/{integrationId}``): not the connector's own.
    secret_name=lambda _connector_id: r"integration/[A-Za-z0-9_-]{1,128}",
    description="Box webhook",
    policy=_box_policy,
    build_hint=box_notification.build_hint,
    build_message=box_notification.build_message,
    deduplication_id=box_notification.deduplication_id,
)

GCS_PUBSUB = ConnectorProfile(
    name="gcs_pubsub",
    kind=gcs_notification.GCS_KIND,
    mapping=gcs_notification.GCS_HINT_MAPPING,
    # Google signs each push; there is no shared secret to store.
    secrets=(),
    proof_verifier="jwt",
    ip_allowlist=False,
    secret_name=lambda _connector_id: r"(?!)",  # matches nothing: the profile has no secret
    description="Google Cloud Storage Pub/Sub push",
    policy=gcs_notification.policy,
    build_hint=gcs_notification.build_hint,
    build_message=gcs_notification.build_message,
    deduplication_id=gcs_notification.deduplication_id,
    context_fields=(gcs_notification.GCS_AUDIENCE_FIELD, gcs_notification.GCS_SENDER_FIELD),
    group_key=gcs_notification.group_key,
)

AZURE_EVENT_GRID = ConnectorProfile(
    name="azure_event_grid",
    kind=azure_notification.AZURE_KIND,
    mapping=azure_notification.AZURE_HINT_MAPPING,
    # The connector's own key secret, as for TAMS, with a grace period on rotation.
    secrets=(ProfileSecret(ref=azure_notification.AZURE_SECRET_REF, grace_in_secret=True),),
    proof_verifier="bearer",
    ip_allowlist=False,
    secret_name=lambda connector_id: re.escape(f"connector/{connector_id}/webhook-key"),
    description="Azure Event Grid webhook",
    policy=azure_notification.policy,
    build_hint=azure_notification.build_hint,
    build_message=azure_notification.build_message,
    deduplication_id=azure_notification.deduplication_id,
    handshake=azure_notification.handshake,
    group_key=azure_notification.group_key,
)

#: What a record or request without a profile means (:data:`models.LEGACY_CONNECTOR_PROFILE`).
DEFAULT_PROFILE = LEGACY_CONNECTOR_PROFILE
PROFILES: dict[str, ConnectorProfile] = {
    p.name: p for p in (TAMS, BOX, GCS_PUBSUB, AZURE_EVENT_GRID)
}


def profile_for(name: str) -> ConnectorProfile | None:
    return PROFILES.get(name)
