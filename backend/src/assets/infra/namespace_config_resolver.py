"""Namespace-config WriteModeResolver — the real resolver.

Implements the ``WriteModeResolver`` protocol
(:mod:`assets.domain.metadata_service`) by calling the Schema Service's
``GET /v1/schemas/blocks/by-namespace/{ns}/config`` ("policy is a short-TTL sync
read" — the one deliberate paradigm exception), replacing the local
``SchemaBindingWriteModeResolver`` default that never contacted Schema.

**Was ``GET /v1/schemas/namespaces/{ns}/config``.** A namespace IS a block in V2, so
namespace governance moved onto the block record and the V1 namespace resource was retired.
Two shape differences follow from that and are handled in :func:`_gate_cfg_from_config`:
the four promotion inputs are nested under ``promotionPolicy`` rather than flat, and
``schemaBindings`` no longer exists — the binding is derived from ``blockId`` +
``activeMajor``, because a namespace can no longer declare a schema other than its own block.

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
SOURCE_SERVICE = "asset-service"

#: Short-TTL cache horizon for the mutable policy class (≤ 60s).
CONFIG_CACHE_TTL_SECONDS: float = 60.0

#: The fail-closed gate config: a ``None`` write_mode routes every write to
#: candidate via the shared gate. Returned for timeouts / 5xx / auth / client
#: exceptions.
_FAIL_CLOSED: dict[str, Any] = {"write_mode": None}

#: The ungoverned gate config: an authoritative 404 means no NAMESPACE record,
#: so the namespace keeps today's direct behavior.
_UNGOVERNED: dict[str, Any] = {"write_mode": "direct"}

_VALID_WRITE_MODES = frozenset({"direct", "gated", "review"})


def _normalize_write_mode(value: Any) -> str:
    """Return the canonical policy value or reject malformed authority data."""
    if not isinstance(value, str):
        raise TypeError(f"writeMode must be a string, got {type(value).__name__}")
    normalized = value.strip().lower()
    if normalized not in _VALID_WRITE_MODES:
        raise ValueError(f"writeMode must be one of {sorted(_VALID_WRITE_MODES)}")
    return normalized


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
            # authoritative absence — so it gets the same fail-closed answer as a 5xx.
            #
            # This must be caught HERE. `_gate_cfg_from_config` runs outside the
            # request try/except above, and `_granularity_from_config` coerces wire values
            # with int()/float() and iterates textFields — so a value the Schema Service
            # could legitimately return (`"targetDurationMs": "20s"`, a non-iterable
            # textFields) escaped `resolve()` entirely and surfaced as a 500. The effect
            # was worse than the malformed policy: a single bad field blocked EVERY
            # write to that namespace, because every write resolves its gate config
            # first. Before the chunk policy existed this function only used .get() and
            # bool(), so it could not raise, and the taxonomy had no arm for it.
            logger.warning(
                "Namespace config projection failed; failing closed to candidate",
                extra={"namespace": namespace},
                exc_info=True,
            )
            return dict(_FAIL_CLOSED)

    # -- WriteModeResolver protocol -------------------------------------------

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:  # noqa: ARG002
        """Resolve one namespace's gate config (short-TTL cached by the shared client).

        ``applied_schemas`` is unused — the authoritative policy is the Schema
        Service NAMESPACE record, not the asset's pinned bindings (that was the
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
    sub-mapping rather than with a chained ``.get(...).get(...)``: a non-mapping
    ``promotionPolicy`` would otherwise raise ``AttributeError``, which is not in the
    fail-closed arm's caught set and would surface as a 500 on the write path instead of a
    candidate.
    """
    promotion = config.get("promotionPolicy")
    if promotion is None:
        promotion = {}
    if not isinstance(promotion, dict):
        raise TypeError(f"promotionPolicy must be a mapping, got {type(promotion).__name__}")
    return {
        "write_mode": _normalize_write_mode(promotion.get("writeMode", "direct")),
        "confidence_threshold": promotion.get("confidenceThreshold"),
        "require_compliant": bool(promotion.get("requireCompliant", True)),
        "versioning_enabled": bool(config.get("versioningEnabled", True)),
        "require_distinct_promoter": bool(promotion.get("requireDistinctPromoter", False)),
        # V2 has no `scope` on a block config: it was vestigial in V1 too (always "asset")
        # and nothing reads it as a gate field. Carried as None so the key's presence still
        # distinguishes an authoritative resolve from the degraded shapes.
        "scope": None,
        "grain": config.get("grain"),
        # The block LINEAGE's governance status (lifecycle.json ``block``): ``archived``
        # is terminal, reached only once every major is archived, and an archived major
        # accepts no writes. Carried so the segment plane can refuse rather than write
        # unvalidated against a block that no longer has a resolvable shape.
        "block_status": config.get("status"),
        # Conformance data for the segment plane: the namespace's own bindings are what an unpinned target
        # validates against, resolved once per request. Only present on an
        # authoritative resolve — the _FAIL_CLOSED and _UNGOVERNED shapes carry
        # neither this nor scope/grain, so a degraded resolve can never be
        # mistaken for a conformant one.
        "schema_bindings": _schema_bindings_from_config(config),
        # Granularity policy. Only present on an authoritative resolve, so
        # a degraded resolve can never coalesce — correct, because a degraded resolve
        # cannot reach production anyway and emitting units against an unknown policy
        # would be a guess about which documents exist.
        #
        # Normalised to snake_case here: the wire shape is camelCase while
        # ``domain.segment_units`` reads snake_case keys, and the adapter layer is
        # where that translation belongs.
        "granularity": _granularity_from_config(config.get("granularity")),
    }


def _schema_bindings_from_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    """The binding list the write path reads, DERIVED rather than read off the wire.

    V1 asked each namespace to carry an explicit ``schemaBindings`` list naming the schemas
    its metadata validates against. V2 has no such list, and its absence is the point rather
    than a gap: **a namespace IS a block**, so "which schema governs this namespace"
    is no longer a stored declaration that can disagree with reality — it is the block at that
    namespace, at its newest major that still resolves.

    So this projects the V2 facts the config returns (``blockId`` and ``resolvableMajor``,
    falling back to ``activeMajor`` for a Schema service that predates the former) into the
    one-element list shape the write path already consumes. That keeps the caller's
    contract — ``{"schemaId": ..., "major": ...}``, which the validator reads under either
    casing — while the V1 concept does not survive into the new API.

    ``resolvableMajor`` rather than ``activeMajor`` because the lifecycle contract makes a
    deprecated major ``resolvable`` with ``acceptsWrites: existing-assignments-only``: a lane
    whose block has only deprecated majors still validates, against the newest deprecated
    one, and the validator's SCHEMA-017 rule then warns. Binding to ``activeMajor`` alone
    left such a lane with no binding at all, so its writes landed unvalidated — on a
    ``direct`` namespace, straight into production with nothing checked.

    Returns ``[]`` when no major resolves. That is an authoritative "nothing to validate
    against", which the write path reads as ``unvalidated`` and never as ``compliant`` —
    correct for a block whose only major is still a draft.

    Raises:
        TypeError: the major is present but not an integer. Malformed policy fails
            closed to candidate through the caller's existing arm rather than validating
            against a guessed major.
    """
    block_id = config.get("blockId")
    major = config.get("resolvableMajor", config.get("activeMajor"))
    if major is None or not block_id:
        return []
    if isinstance(major, bool) or not isinstance(major, int):
        raise TypeError(f"resolvableMajor must be an integer, got {type(major).__name__}")
    return [{"schemaId": block_id, "major": major}]


def _granularity_from_config(granularity: dict[str, Any] | None) -> dict[str, Any] | None:
    """Project the camelCase granularity policy onto the builder's snake_case keys.

    **Every key the policy carries must be projected here.** A key this function
    forgets does not fail — it silently takes the builder's default, which for the
    role fields means "no fields have roles" and for ``phrase_padding_ms`` means "no
    padding". Both produce units that look correct and are wrong: unroled fields
    flatten to the union of their members' values and over-match, and missing padding
    drops boundary-straddling phrases. That is why the four role keys travel even
    though three of them were added after this adapter was written.

    Returns None for an absent policy rather than a fabricated disabled one, so
    "no policy declared" and "a policy that is switched off" stay distinguishable
    — the builder treats both as 1:1 emission, but a log or a debug read should not
    have to guess which happened.

    Raises:
        TypeError: the policy is present but not a mapping, or a field cannot be
            coerced to its declared type.
        ValueError: a numeric field holds a non-numeric string.

    Both are caught by :meth:`NamespaceConfigWriteModeResolver._fetch_config` and
    answered as unresolvable policy (fail closed to candidate) — never as an
    authoritative absence.
    """
    # ABSENT is `None` (key missing, or `null` on the wire) or an empty mapping — an author
    # who wrote `{}` expressed nothing. A PRESENTED FALSY NON-MAPPING (`""`, `0`, `False`) is
    # a different thing: it is a value the config stated, so it is malformed policy and must
    # reach the guard below. Testing `not granularity` first read all of them as absence,
    # which meant the isinstance guard never ran for the values most likely to be a mistake.
    if granularity is None or granularity == {}:
        return None
    if not isinstance(granularity, dict):
        # A non-mapping policy (`"granularity": "enabled"`, a list) is a malformed
        # policy, not an absent one, so it must NOT collapse to None — that would
        # silently emit 1:1 while reporting a policy. Raising here routes it into the
        # caller's fail-closed arm alongside the uncoercible-field cases. Without this
        # the `.get` below raises AttributeError, which that arm does not catch, and
        # the read escapes as a 500 for every write to the namespace.
        raise TypeError(f"granularity policy must be a mapping, got {type(granularity).__name__}")
    return {
        "enabled": bool(granularity.get("enabled", False)),
        "policy_version": int(granularity.get("policyVersion", 1) or 1),
        "target_duration_ms": int(granularity.get("targetDurationMs", 0) or 0),
        "minimum_duration_ms": int(granularity.get("minimumDurationMs", 0) or 0),
        "maximum_duration_ms": int(granularity.get("maximumDurationMs", 0) or 0),
        "boundary_strategy": str(granularity.get("boundaryStrategy", "fixed") or "fixed"),
        "boundary_snap_tolerance_ms": int(granularity.get("boundarySnapToleranceMs", 0) or 0),
        "inclusion_threshold": float(granularity.get("inclusionThreshold", 0.0) or 0.0),
        "emit_partial_final_unit": bool(granularity.get("emitPartialFinalUnit", True)),
        # Forward-only padding of the PHRASE surface. Zero here silently drops every
        # boundary-straddling phrase, which reads as "search missed it".
        "phrase_padding_ms": int(granularity.get("phrasePaddingMs", 0) or 0),
        # The four field roles. Each has a distinct failure mode when it goes missing:
        # no text_fields leaves units searchably inert; no correlation_fields lets a
        # unit span two speakers or two people and over-match; no aggregate_fields
        # leaves a numeric multi-valued so a range filter matches on ANY member; no
        # member_fields drops the drill-down payload.
        "text_fields": [str(name) for name in (granularity.get("textFields") or [])],
        "correlation_fields": [str(name) for name in (granularity.get("correlationFields") or [])],
        # `.items()` on a non-mapping raises AttributeError, which the caller's
        # `except (TypeError, ValueError)` does NOT catch — so a policy carrying
        # `aggregateFields: ["duration"]` escaped as a 500 on every write to the
        # namespace. The same failure the mapping guard above exists to prevent, one level
        # down: a list is a plausible thing for an author to send here, because every
        # other role field IS a list.
        "aggregate_fields": _aggregate_fields(granularity.get("aggregateFields")),
        "member_fields": [str(name) for name in (granularity.get("memberFields") or [])],
    }


def _aggregate_fields(aggregate_fields: Any) -> dict[str, str]:
    """``{field: function}``, or a TypeError the caller can fail closed on.

    Absent means "no aggregate roles", which is a real authoritative answer — a lane with
    no numeric multi-valued field needs none. A PRESENTED non-mapping is malformed policy:
    reading it as absence would leave a numeric field multi-valued so a range filter
    matches on ANY member, which looks like a working filter.
    """
    if aggregate_fields is None:
        return {}
    if not isinstance(aggregate_fields, dict):
        raise TypeError(
            f"granularity.aggregateFields must be a mapping of field to function, "
            f"got {type(aggregate_fields).__name__}"
        )
    return {str(k): str(v) for k, v in aggregate_fields.items()}


def build_default_resolver() -> NamespaceConfigWriteModeResolver:
    """Build the module-default namespace-config resolver for the Asset path."""
    return NamespaceConfigWriteModeResolver()
