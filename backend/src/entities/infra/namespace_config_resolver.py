"""Namespace-config WriteModeResolver — Entity parity.

Mirror of ``assets.infra.namespace_config_resolver``: implements the
``WriteModeResolver`` protocol (:mod:`entities.domain.metadata_service`) by
calling the Schema Service's ``GET /v1/schemas/blocks/by-namespace/{ns}/config``
("policy is a short-TTL sync read" — the one deliberate paradigm exception),
replacing the local ``SchemaBindingWriteModeResolver`` default that never
contacted Schema. The entity metadata plane's namespaces are ``(entity, whole)``
and — when the relationship-metadata path lands — ``(relationship, whole)``
NAMESPACE records; the config endpoint is namespace-keyed and returns the
scope/grain in the body.

Two-class cache model: namespace policy is the MUTABLE class, so it is
memoized with a **short TTL (≤ 60s)** per ``(tenant, namespace)`` — a config
PATCH takes effect on the write path within the TTL. Immutable
compiled artifacts are the validator's concern, not this resolver's.

Fail-closed taxonomy (each shape pinned by tests)
-------------------------------------------------
* **Authoritative 404** from a *successful, authenticated* call → ``direct``:
  no NAMESPACE record means the namespace is ungoverned, and absence of
  governance is not a failure.
* **Everything else fails closed to ``candidate``** — timeouts, 5xx, auth
  failures (401/403), network errors, and any unexpected client exception. A
  ``None`` ``write_mode`` is the gate's fail-closed sentinel
  (:func:`shared_utilities.metadata_gate.resolve_gate_outcome` → candidate).

Config fields consumed: ``writeMode``, ``confidenceThreshold``,
``requireCompliant``, ``versioningEnabled``, ``requireDistinctPromoter`` — all
surfaced under the resolver's returned dict so the write path reads them without
a second call.

Tenant scoping: the ``WriteModeResolver.resolve`` protocol takes no tenant, so
the adapter reads it from the ambient request context at call time (mirroring
``CompiledSchemaValidator``). One module-level instance is wired as the write
path's default resolver.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from shared_utilities.request_context import get_request_context
from shared_utilities.schema_client import SchemaClient, SchemaUnavailableError
from shared_utilities.service_urls import base_url_configured

logger = logging.getLogger(__name__)

#: The authorizer resolves this name to the service's ceiling (``schemas:read``).
SOURCE_SERVICE = "entity-service"

#: Short-TTL cache horizon for the mutable policy class (≤ 60s).
CONFIG_CACHE_TTL_SECONDS: float = 60.0

#: The fail-closed gate config: a ``None`` write_mode routes every write to
#: candidate via the shared gate. Returned for timeouts / 5xx / auth / client
#: exceptions.
_FAIL_CLOSED: dict[str, Any] = {"write_mode": None}

#: The ungoverned gate config: an authoritative 404 means no NAMESPACE record,
#: so the namespace keeps today's direct behavior.
_UNGOVERNED: dict[str, Any] = {"write_mode": "direct"}


class NamespaceConfigWriteModeResolver:
    """Resolves per-namespace gate config from the Schema Service config endpoint.

    Args:
        http_client: Optional client for the shared ``SchemaClient`` (a test seam). When
            omitted the shared client signs and sends through ``HttpClient`` on
            ``PLATFORM_API_BASE_URL`` (8 s, one retry).
        ttl_seconds: Cache horizon for the mutable policy class (default 60s).
        clock: Injectable monotonic clock (tests fast-forward the TTL).
    """

    def __init__(
        self,
        *,
        http_client: Any = None,
        ttl_seconds: float = CONFIG_CACHE_TTL_SECONDS,
        clock: Any = time.monotonic,
    ) -> None:
        self._injected = http_client is not None
        # The shared client holds each authoritative answer (a config or a 404) for the TTL,
        # per (tenant, namespace). A failure is not held: the next write asks again.
        self._schema = SchemaClient(
            source_service=SOURCE_SERVICE,
            http_client=http_client,
            config_ttl_seconds=ttl_seconds,
            clock=clock,
        )

    # -- Config fetch + fail-closed taxonomy ----------------------------------

    def _fetch_config(self, namespace: str) -> dict[str, Any]:
        """Read the namespace config through ``SchemaClient``, mapping every failure.

        Returns a gate-config dict. ``direct`` only for an authoritative 404; every other
        outcome (no base URL, timeout, 5xx, auth, network, an unreadable 2xx) fails closed
        to candidate.
        """
        if not self._injected and not base_url_configured():
            logger.warning(
                "No platform API base URL configured; namespace config unresolvable "
                "(failing closed to candidate)",
                extra={"namespace": namespace},
            )
            return dict(_FAIL_CLOSED)

        try:
            data = self._schema.namespace_config(get_request_context().tenant_id, namespace)
        except SchemaUnavailableError:
            logger.warning(
                "Namespace config resolve failed; failing closed to candidate",
                extra={"namespace": namespace},
                exc_info=True,
            )
            return dict(_FAIL_CLOSED)
        if data is None:
            # Authoritative not-found from a successful authenticated call:
            # ungoverned namespace → direct.
            return dict(_UNGOVERNED)

        try:
            return _gate_cfg_from_config(data)
        except (TypeError, ValueError):
            # A 2xx body the projection cannot coerce is unresolvable policy, not an
            # authoritative answer. Guarded here rather than left to escape: the projection
            # validates the Schema Service's wire shape (a non-mapping `promotionPolicy`, a
            # non-integer `activeMajor`), and an uncaught raise from it would 500 the write
            # instead of routing it to candidate — turning a malformed policy document into
            # an outage rather than a degrade.
            logger.warning(
                "Namespace config body could not be projected; failing closed to candidate",
                extra={"namespace": namespace},
                exc_info=True,
            )
            return dict(_FAIL_CLOSED)

    # -- WriteModeResolver protocol -------------------------------------------

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:  # noqa: ARG002
        """Resolve one namespace's gate config (short-TTL cached by the shared client).

        ``applied_schemas`` is unused — the authoritative policy is the Schema
        Service NAMESPACE record, not the entity's pinned bindings (that was the
        stub's heuristic). Kept in the signature for protocol compatibility.
        """
        return dict(self._fetch_config(namespace))


def _gate_cfg_from_config(config: dict[str, Any]) -> dict[str, Any]:
    """Project the config wire shape onto the gate-config dict the write path reads.

    Surfaces ``versioning_enabled`` and ``require_distinct_promoter`` alongside
    the gate inputs so the write path (simple-write degrade,
    four-eyes) reads them without a second call.

    **The four promotion inputs arrive NESTED under ``promotionPolicy``** in the V2 block
    config, where V1's namespace config returned them flat. Read through a checked
    sub-mapping rather than a chained ``.get(...).get(...)``: a non-mapping
    ``promotionPolicy`` would otherwise raise ``AttributeError``, which is not in the caller's
    caught set and would surface as a 500 on the write path instead of a candidate.
    """
    promotion = config.get("promotionPolicy")
    if promotion is None:
        promotion = {}
    if not isinstance(promotion, dict):
        raise TypeError(f"promotionPolicy must be a mapping, got {type(promotion).__name__}")
    return {
        "write_mode": promotion.get("writeMode", "direct"),
        "confidence_threshold": promotion.get("confidenceThreshold"),
        "require_compliant": bool(promotion.get("requireCompliant", True)),
        "versioning_enabled": bool(config.get("versioningEnabled", True)),
        "require_distinct_promoter": bool(promotion.get("requireDistinctPromoter", False)),
        # V2 has no `scope` on a block config: it was vestigial in V1 too (always "asset").
        # Carried as None so the key's presence still distinguishes an authoritative resolve
        # from the degraded shapes.
        "scope": None,
        "grain": config.get("grain"),
        # Derived, not read off the wire: V2 has no `schemaBindings`, because a namespace IS
        # a block, so the binding is the block at that namespace at its newest ACTIVE major.
        # `[]` means "no contract yet" (a draft-only block), which reads as unvalidated.
        "schema_bindings": _schema_bindings_from_config(config),
    }


def _schema_bindings_from_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The binding list, DERIVED from the V2 facts rather than read off the wire.

    V1 asked each namespace to carry an explicit ``schemaBindings`` list. V2 has none, and its
    absence is the point rather than a gap: a namespace IS a block, so "which schema
    governs this namespace" is no longer a stored declaration that can disagree with reality.

    Raises:
        TypeError: ``activeMajor`` is present but not an integer — malformed policy, which
            fails closed to candidate through the caller's existing arm rather than validating
            against a guessed major.
    """
    block_id = config.get("blockId")
    active_major = config.get("activeMajor")
    if active_major is None or not block_id:
        return []
    if isinstance(active_major, bool) or not isinstance(active_major, int):
        raise TypeError(f"activeMajor must be an integer, got {type(active_major).__name__}")
    return [{"schemaId": block_id, "major": active_major}]


def build_default_resolver() -> NamespaceConfigWriteModeResolver:
    """Build the module-default namespace-config resolver for the Entity path."""
    return NamespaceConfigWriteModeResolver()
