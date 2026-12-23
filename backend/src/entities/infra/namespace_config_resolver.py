"""Namespace-config WriteModeResolver — Entity parity.

Mirror of ``assets.infra.namespace_config_resolver``: implements the
``WriteModeResolver`` protocol (:mod:`entities.domain.metadata_service`) by
calling the Schema Service's ``GET /v1/schemas/blocks/by-namespace/{ns}/config``
("policy is a short-TTL sync read" — the one deliberate paradigm exception).
The entity metadata plane's namespaces are ``(entity, whole)``
and — when the relationship-metadata path lands — ``(relationship, whole)``
NAMESPACE records; the config endpoint is namespace-keyed and returns the
scope/grain in the body.

Two-class cache model: namespace policy is the MUTABLE class, so it is
memoized with a **short TTL (≤ 60s)** per ``(tenant, namespace)`` — a config
PATCH takes effect on the write path within the TTL. Immutable
compiled artifacts are the validator's concern, not this resolver's.

The namespace rule (each shape pinned by tests)
-----------------------------------------------
``resolve`` returns a gate config or raises one of three errors; it never answers "direct"
for a namespace it could not read:

* **Authoritative 404** -> :class:`~shared_utilities.namespace_governance.NamespaceNotGoverned`
  (422): no block claims the namespace.
* **A block with no usable major** (draft only, or archived) ->
  :class:`~shared_utilities.namespace_governance.NamespaceNoUsableMajor` (422).
* **Everything else** -> :class:`~shared_utilities.schema_client.SchemaUnavailableError`
  (503): timeouts, 5xx, auth failures (401/403), network errors, no base URL, an unreadable
  body and any unexpected client exception.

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

from shared_utilities.namespace_governance import (
    NamespaceNotGoverned,
    require_usable_block,
    usable_major,
)
from shared_utilities.request_context import get_request_context
from shared_utilities.schema_client import SchemaClient, SchemaUnavailableError
from shared_utilities.service_urls import base_url_configured

logger = logging.getLogger(__name__)

#: The authorizer resolves this name to the service's ceiling (``schemas:read``).
SOURCE_SERVICE = "entity-service"

#: Short-TTL cache horizon for the mutable policy class (≤ 60s).
CONFIG_CACHE_TTL_SECONDS: float = 60.0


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
        # The shared client holds a real config for the TTL, per (tenant, namespace). A 404 and
        # a failure are not held: the next write asks again.
        self._schema = SchemaClient(
            source_service=SOURCE_SERVICE,
            http_client=http_client,
            config_ttl_seconds=ttl_seconds,
            clock=clock,
        )

    # -- Config fetch + fail-closed taxonomy ----------------------------------

    def _fetch_config(self, namespace: str) -> dict[str, Any]:
        """Read the namespace config through ``SchemaClient`` and apply the namespace rule.

        Raises:
            NamespaceNotGoverned: the Schema service answered a clean 404.
            NamespaceNoUsableMajor: the block has no major a writer may validate against.
            SchemaUnavailableError: anything else, including a body that cannot be projected.
        """
        if not self._injected and not base_url_configured():
            raise SchemaUnavailableError(
                "PLATFORM_API_BASE_URL is not configured; the namespace config cannot be read"
            )

        data = self._schema.namespace_config(get_request_context().tenant_id, namespace)
        if data is None:
            raise NamespaceNotGoverned(namespace)
        try:
            require_usable_block(namespace, data)
            return _gate_cfg_from_config(data)
        except (TypeError, ValueError) as exc:
            # A 2xx body the projection cannot coerce is unreadable policy, not an
            # authoritative answer: the write is refused 503 rather than guessed at.
            logger.warning(
                "Namespace config body could not be projected",
                extra={"namespace": namespace},
                exc_info=True,
            )
            raise SchemaUnavailableError(
                f"The namespace config of '{namespace}' could not be read: {type(exc).__name__}"
            ) from exc

    # -- WriteModeResolver protocol -------------------------------------------

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:  # noqa: ARG002
        """Resolve one namespace's gate config (short-TTL cached by the shared client).

        ``applied_schemas`` is unused — the authoritative policy is the Schema
        Service block config, not the entity's pinned bindings. Kept in the signature for
        protocol compatibility.

        Raises:
            NamespaceNotGoverned, NamespaceNoUsableMajor, SchemaUnavailableError: see the
                module docstring.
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
    caught set and would surface as a 500 on the write path instead of a 503.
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
        # The block's scope (``asset``, ``representation``, ``entity``...). The write paths
        # refuse a scope they do not serve; ``None`` when the service predates the field.
        "scope": config.get("scope") or None,
        "grain": config.get("grain"),
        # Derived, not read off the wire: V2 has no `schemaBindings`, because a namespace IS
        # a block, so the binding is the block at that namespace at its newest major that still
        # resolves (the caller has already refused a block with none).
        "schema_bindings": _schema_bindings_from_config(config),
    }


def _schema_bindings_from_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The binding list, DERIVED from the V2 facts rather than read off the wire.

    V1 asked each namespace to carry an explicit ``schemaBindings`` list. V2 has none, and its
    absence is the point rather than a gap: a namespace IS a block, so "which schema
    governs this namespace" is no longer a stored declaration that can disagree with reality.

    Raises:
        TypeError: the major is present but not an integer, which the resolver answers 503
            rather than validating against a guessed major.
    """
    major = usable_major(config)
    block_id = config.get("blockId")
    if major is None or not block_id:
        return []
    return [{"schemaId": block_id, "major": major}]


def build_default_resolver() -> NamespaceConfigWriteModeResolver:
    """Build the module-default namespace-config resolver for the Entity path."""
    return NamespaceConfigWriteModeResolver()
