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
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from shared_utilities.webhooks.verifiers import AuthMode, AuthPolicy, VerifierSpec

from . import box_notification, connector_notification
from .models import LEGACY_CONNECTOR_PROFILE, EndpointMapping

__all__ = ["DEFAULT_PROFILE", "PROFILES", "ConnectorProfile", "ProfileSecret", "profile_for"]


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
    policy: Callable[[list[str] | None], AuthPolicy]
    build_hint: Callable[[bytes, str], Any]
    build_message: Callable[..., dict[str, Any]]
    deduplication_id: Callable[..., str]


def _tams_policy(ip_allowlist: list[str] | None) -> AuthPolicy:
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


def _box_policy(ip_allowlist: list[str] | None) -> AuthPolicy:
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

#: What a record or request without a profile means (:data:`models.LEGACY_CONNECTOR_PROFILE`).
DEFAULT_PROFILE = LEGACY_CONNECTOR_PROFILE
PROFILES: dict[str, ConnectorProfile] = {p.name: p for p in (TAMS, BOX)}


def profile_for(name: str) -> ConnectorProfile | None:
    return PROFILES.get(name)
