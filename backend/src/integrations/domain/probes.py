"""Connection probes: what ``POST /integrations/{id}/test`` checks, per provider.

Pure domain, no AWS import and no I/O. A probe receives the integration's parsed
credential and an optional :class:`ProbeExpectations`, and returns a
:class:`ProbeOutcome` naming every check it made, a closed reason code and a typed,
non-secret set of facts. Probes that contact a remote system live in
``infra/probes/`` and are registered there; :class:`DefaultProbe` (here) serves every
``(provider, type)`` without one and keeps the original "the secret is readable"
result.

Adding a provider means one module under ``infra/probes/`` and one entry in its
``PROBES`` tuple. Nothing here, in the service or in the route names a provider.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Literal, Protocol

from pydantic import ConfigDict

from shared_utilities.models import BaseResponse

#: Total time a probe may spend, secret read excluded (API Gateway allows 29 s). It
#: covers two 5 s requests and the DNS checks; the connectors API's 20 s test-call
#: timeout covers it plus a cold start of the integrations API.
PROBE_BUDGET_SECONDS = 12.0

#: Today's wording for the default probe, kept so a caller reading only ``message``
#: sees no change.
DEFAULT_PASS_MESSAGE = "Credential is readable (the external system was not contacted)"


class CheckName(StrEnum):
    """Every check a probe or the service can report, in the order they run."""

    CREDENTIAL_READABLE = "credential_readable"
    CREDENTIAL_COMPLETE = "credential_complete"
    URLS_ALLOWED = "urls_allowed"
    SAME_ENDPOINT = "same_endpoint"
    CONFIGURED_SCOPES = "configured_scopes"
    TOKEN_GRANTED = "token_granted"
    GRANTED_SCOPES = "granted_scopes"
    SERVICE_REACHABLE = "service_reachable"


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


class ProbeReason(StrEnum):
    """Why a test passed or failed. Closed: the UI translates each one."""

    OK = "OK"
    CREDENTIAL_UNREADABLE = "CREDENTIAL_UNREADABLE"
    CREDENTIAL_INCOMPLETE = "CREDENTIAL_INCOMPLETE"
    #: An OAuth integration that nobody has signed in to yet: it holds no token.
    NOT_SIGNED_IN = "NOT_SIGNED_IN"
    URL_NOT_ALLOWED = "URL_NOT_ALLOWED"
    EXPECTATION_UNSUPPORTED = "EXPECTATION_UNSUPPORTED"
    ENDPOINT_MISMATCH = "ENDPOINT_MISMATCH"
    SAME_ENDPOINT_UNRESOLVED = "SAME_ENDPOINT_UNRESOLVED"
    SCOPE_MISSING = "SCOPE_MISSING"
    #: The integration holds no webhook signing key, so a webhook could not be verified.
    WEBHOOK_KEY_MISSING = "WEBHOOK_KEY_MISSING"
    ADMIN_GRANTED = "ADMIN_GRANTED"
    AUTH_REFUSED = "AUTH_REFUSED"
    UNREACHABLE = "UNREACHABLE"
    NOT_A_TAMS_STORE = "NOT_A_TAMS_STORE"
    UPSTREAM_ERROR = "UPSTREAM_ERROR"
    PROBE_ERROR = "PROBE_ERROR"


@dataclass(frozen=True, slots=True)
class ProbeKey:
    """Which integrations a probe serves: provider and type, case-folded."""

    provider: str
    type: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider", (self.provider or "").strip().casefold())
        object.__setattr__(self, "type", str(self.type or "").strip().casefold())


@dataclass(frozen=True, slots=True)
class ProbeExpectations:
    """What the caller needs the credential to be able to do (all optional)."""

    #: ``webhook`` is a TAMS write integration used to register the store's webhook:
    #: read and write, never admin, no delete. ``webhook_signing`` is an integration whose
    #: secret holds the keys a sender signs its webhooks with (Box): the probe says whether
    #: a key is stored, never the key.
    purpose: Literal["read", "write", "webhook", "webhook_signing"] | None = None
    required_scopes: frozenset[str] = field(default_factory=frozenset)
    same_endpoint_as: str | None = None

    NONE: ClassVar[ProbeExpectations]

    @property
    def is_empty(self) -> bool:
        return self.purpose is None and not self.required_scopes and not self.same_endpoint_as

    @property
    def probe_expectations(self) -> bool:
        """Whether a probe itself is asked to verify something (``sameEndpointAs`` is
        the service's check, made before the probe runs)."""
        return self.purpose is not None or bool(self.required_scopes)


ProbeExpectations.NONE = ProbeExpectations()


class ProbeCheck(BaseResponse):
    name: CheckName
    status: CheckStatus


class ProbeFacts(BaseResponse):
    """Non-secret facts a probe learned. A typed allowlist: a probe cannot add a field
    this model does not declare, which is what keeps a secret out of the result."""

    model_config = ConfigDict(extra="forbid")

    endpoint_host: str | None = None
    token_host: str | None = None
    granted_scopes: list[str] | None = None
    service_api_version: str | None = None


@dataclass(frozen=True, slots=True)
class ProbeOutcome:
    passed: bool
    reason: ProbeReason
    message: str
    checks: tuple[ProbeCheck, ...]
    facts: ProbeFacts = field(default_factory=ProbeFacts)


def checks_until(
    order: Iterable[CheckName],
    results: Mapping[CheckName, CheckStatus],
) -> tuple[ProbeCheck, ...]:
    """Every check in ``order``: its result when it ran, ``skipped`` otherwise."""
    return tuple(
        ProbeCheck(name=name, status=results.get(name, CheckStatus.SKIPPED)) for name in order
    )


class ConnectionProbe(Protocol):
    """A provider's connection test."""

    name: str
    keys: tuple[ProbeKey, ...]

    def run(
        self,
        credentials: Mapping[str, Any],
        expect: ProbeExpectations,
        deadline: float,
    ) -> ProbeOutcome:
        """Test the credential; ``deadline`` is a ``time.monotonic()`` value."""
        ...

    def endpoint_host(self, credentials: Mapping[str, Any]) -> str | None:
        """The host ``sameEndpointAs`` compares, or ``None`` when there is none. Pure."""
        ...


class DefaultProbe:
    """Every integration without a provider probe: the secret is readable, nothing more.

    The service reads the secret before any probe runs, so reaching :meth:`run` means
    it was readable. An expectation cannot be verified without contacting the
    provider, so any expectation fails with ``EXPECTATION_UNSUPPORTED``.
    """

    name = "default"
    keys: tuple[ProbeKey, ...] = ()

    def run(
        self,
        credentials: Mapping[str, Any],  # noqa: ARG002 (protocol signature)
        expect: ProbeExpectations,
        deadline: float,  # noqa: ARG002 (protocol signature)
    ) -> ProbeOutcome:
        readable = (ProbeCheck(name=CheckName.CREDENTIAL_READABLE, status=CheckStatus.PASSED),)
        if not expect.is_empty:
            return ProbeOutcome(
                passed=False,
                reason=ProbeReason.EXPECTATION_UNSUPPORTED,
                message=(
                    "This integration's provider has no connection probe, so the "
                    "expectation cannot be checked"
                ),
                checks=readable,
            )
        return ProbeOutcome(
            passed=True, reason=ProbeReason.OK, message=DEFAULT_PASS_MESSAGE, checks=readable
        )

    def endpoint_host(self, credentials: Mapping[str, Any]) -> str | None:  # noqa: ARG002
        return None


class ProbeRegistry:
    """Probes by ``(provider, type)``; anything unregistered gets the default."""

    def __init__(self, default: ConnectionProbe | None = None) -> None:
        self._default: ConnectionProbe = default or DefaultProbe()
        self._probes: dict[ProbeKey, ConnectionProbe] = {}

    def register(self, probe: ConnectionProbe) -> None:
        """Add ``probe`` for each of its keys; a key already claimed is a ``ValueError``,
        so two modules cannot silently serve one provider."""
        for key in probe.keys:
            if key in self._probes:
                raise ValueError(
                    f"connection probe {probe.name!r} claims ({key.provider}, {key.type}), "
                    f"already served by {self._probes[key].name!r}"
                )
        for key in probe.keys:
            self._probes[key] = probe

    def for_key(self, key: ProbeKey) -> ConnectionProbe:
        return self._probes.get(key, self._default)

    @property
    def default(self) -> ConnectionProbe:
        return self._default
