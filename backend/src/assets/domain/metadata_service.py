"""Schema-scoped, in-process metadata validation.

A ``PATCH /assets/{id}/metadata`` body is schema-scoped — top-level keys are the
applied schema/namespace ids whose fields are being patched. The Asset Service
validates the patch **in-process** against the cached compiled JSON Schema for
each applied schema's pinned MAJOR, recomputes ``compliance_status`` +
``validation_errors``, persists per-namespace metadata, and returns 200 (compliant
/ unvalidated) or 422 ``ASSET_VALIDATION_FAILED`` (non_compliant — change not
persisted).

Persistence is copy-on-write versioned: each namespace write appends
an immutable ``MetaVersion`` (``META#NS#{ns}#VERSION#{n}``), repoints the
``production`` alias (``META#NS#{ns}#ALIAS``), and keeps the flat
``META#CORE.metadata`` mirror equal to the production value so current readers
are unchanged. Pre-existing flat values are lazily migrated to ``VERSION#1`` on
first touch.

The compiled-schema fetch is a deferred seam (mirrors ``resolve_authz``): the
Schema Service distributes a consumer-cached compiled JSON Schema; until that
wiring lands, the default validator is permissive (writes are accepted and
recorded as ``compliant`` when schemas are pinned, ``unvalidated`` when none are).
Inject a real validator to exercise the 422 path.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from aws_lambda_powertools import Logger
from domain.base_metadata import BASE_NAMESPACE, base_value, normalize_base_fields
from domain.metadata_enforcement import (
    MetadataGrantDenied,
    MetadataTooLarge,
    WriteModeOverrideDenied,
    assert_metadata_fits,
    assert_write_grant,
    authorize_write_mode_override,
    editability_errors,
)
from domain.models import ComplianceStatus

from shared_utilities import provenance as provenance_contract
from shared_utilities.metadata_gate import OUTCOME_PRODUCTION, resolve_gate_outcome
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

__all__ = [
    "MetadataValidator",
    "PermissiveValidator",
    "WriteModeResolver",
    "SchemaBindingWriteModeResolver",
    "MetadataResult",
    "MetadataGrantDenied",
    "MetadataTooLarge",
    "WriteModeOverrideDenied",
    "DistinctPromoterRequired",
    "NonVersionedDryRunRejected",
    "apply_metadata_patch",
    "MetadataVersionConflict",
    "record_system_namespace_write",
    "record_migration_namespace_write",
    "repoint_production",
    "resolve_metadata_read",
    "project_version_record",
    "diff_namespace_versions",
]


class DistinctPromoterRequired(Exception):
    """A four-eyes namespace was promoted by the candidate's own author.

    Raised only when the namespace promotion policy sets
    ``requireDistinctPromoter=true`` (default off) AND the promoting principal
    equals the candidate version's author. The route maps this to 403.
    Self-promotion is otherwise a first-class flow — this fires only under the
    opt-in four-eyes control.
    """

    def __init__(self, namespace: str, n: int, author: str) -> None:
        self.namespace = namespace
        self.version = n
        self.author = author
        super().__init__(
            f"Namespace '{namespace}' requires a distinct promoter: version {n} "
            f"was authored by the promoting principal ('{author}') "
            f"(requireDistinctPromoter)."
        )


class MetadataVersionConflict(Exception):
    """The namespace's production version is not the one the caller edited.

    Raised when a write names the version it was based on (``expected_versions``)
    and production has moved since. Nothing is published; the route maps it to 409
    ``VERSION_CONFLICT`` with the current version so the caller can re-read.
    """

    def __init__(self, namespace: str, expected: int, current: int) -> None:
        self.namespace = namespace
        self.expected = expected
        self.current = current
        super().__init__(
            f"Namespace '{namespace}' is at version {current}, not {expected}; "
            "read it again and reapply the change"
        )


class NonVersionedDryRunRejected(Exception):
    """A dry-run/preview (or forced-candidate) write hit a non-versioned namespace.

    ``versioningEnabled=false`` degrades a write to a simple mirror field write
    with no candidate slot — so there is nowhere to *hold* a dry-run/test write.
    The write path rejects it; the route maps this to 422. Carries
    the offending namespace for a field-level error.
    """

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        super().__init__(
            f"Dry-run/preview writes are rejected for non-versioned namespace "
            f"'{namespace}': there is no candidate slot to hold them."
        )


class UnresolvedNamespaceReference(Exception):
    """A write targeted a namespace that is still a template placeholder.

    Cross-resource references in a template body (``{{ref:schema.transcript.summary}}``) are rebound by the import engine to the id the Schema Service minted.
    A body assembled by hand — or imported outside the package that declares the
    sibling resource — carries the token through unresolved, and the asset-whole
    plane has no namespace-record requirement to stop it: the write SUCCEEDS and
    mints a namespace literally named ``{{ref:schema.transcript.summary}}``.

    Found live on `<prefix>-<env>`: a transcription pipeline wrote a real transcript
    summary under exactly that name for two assets, and every downstream surface
    (metadata panel, projection, facets) read it as an ordinary namespace, so
    nothing looked broken. The segment plane already fails this loudly — it
    404s a namespace with no record — and this is the asset-whole counterpart.

    Deliberately narrow: it rejects only an unresolved placeholder, not "a
    namespace with no record". System namespaces such as ``technical`` are
    written today WITHOUT a namespace record, so requiring one here would break
    the technical-metadata worker; whether those should be registered is a
    separate design question. ``{{`` can never appear in a legitimate namespace
    id, so this guard has no false positives.

    The route maps this to 422.
    """

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        super().__init__(
            f"Namespace '{namespace}' is an unresolved template reference. A "
            "'{{ref:...}}' placeholder is rebound at import to the id the Schema "
            "Service minted; writing it as a namespace name would create one named "
            "after the placeholder."
        )


def assert_namespace_resolved(namespace: str) -> None:
    """Raise :class:`UnresolvedNamespaceReference` if *namespace* is a placeholder.

    The single guard for every asset-whole write path (system envelope and user
    patch). Matches on the mustache delimiters rather than the ``ref:`` prefix so
    any unresolved template token is caught, not just cross-resource references.
    """
    if "{{" in namespace or "}}" in namespace:
        raise UnresolvedNamespaceReference(namespace)


class MetadataValidator(Protocol):
    """Validates a schema-scoped metadata patch against the asset's applied schemas."""

    def validate(
        self, applied_schemas: list[dict], patch: dict
    ) -> tuple[ComplianceStatus, list[dict]]:
        """Return (compliance_status, validation_errors[{field, rule, message}])."""
        ...


class PermissiveValidator:
    """Default validator until the Schema Service compiled-cache is wired.

    Marks the write ``unvalidated`` when the asset has no pinned schemas, else
    ``compliant``. It never rejects — replace with a compiled-JSON-Schema
    validator (Schema Service Model-B) to enable the 422 path.
    """

    def validate(
        self,
        applied_schemas: list[dict],
        patch: dict,  # noqa: ARG002
    ) -> tuple[ComplianceStatus, list[dict]]:
        if not applied_schemas:
            return ComplianceStatus.UNVALIDATED, []
        return ComplianceStatus.COMPLIANT, []


_DEFAULT_VALIDATOR: MetadataValidator = PermissiveValidator()


class WriteModeResolver(Protocol):
    """Resolves a namespace's write-mode gate config.

    Returns ``{"write_mode": "direct"|"gated"|"review", "confidence_threshold":
    float | None, "require_compliant": bool}``. Raising is treated as
    *unresolvable* by the caller and fails closed to candidate. When the Schema
    Service namespace-config endpoint lands (
    ``GET /v1/schemas/namespaces/{ns}/config``), its client replaces the
    default resolver under this same protocol.
    """

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:
        """Return the gate config for one namespace."""
        ...


class SchemaBindingWriteModeResolver:
    """Default resolver: reads gate config off the asset's pinned schema bindings.

    A binding entry whose ``schema_id`` equals the namespace may carry
    ``write_mode`` / ``confidence_threshold`` / ``require_compliant``. No
    binding, or a binding without ``write_mode``, resolves to ``direct`` —
    ungoverned namespaces keep today's behavior (fail-closed applies to
    resolution ERRORS and unknown modes, never to the absence of governance).
    """

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:
        for binding in applied_schemas or []:
            if isinstance(binding, dict) and binding.get("schema_id") == namespace:
                return {
                    "write_mode": binding.get("write_mode", "direct"),
                    "confidence_threshold": binding.get("confidence_threshold"),
                    "require_compliant": binding.get("require_compliant", True),
                }
        return {"write_mode": "direct"}


_DEFAULT_WRITE_MODE_RESOLVER: WriteModeResolver = SchemaBindingWriteModeResolver()


@dataclass
class MetadataResult:
    """Outcome of a metadata patch. ``updated_core`` is None when validation failed."""

    compliance_status: ComplianceStatus
    validation_errors: list[dict] = field(default_factory=list)
    updated_core: dict | None = None
    updated_namespaces: list[str] = field(default_factory=list)
    created_versions: dict[str, int] = field(default_factory=dict)
    # Per-namespace gate outcomes:
    # [{"namespace", "version", "state": "production"|"candidate", "write_mode"}]
    results: list[dict] = field(default_factory=list)
    # Namespaces written through the non-versioned simple-write path.
    # These advance the mirror + emit AssetMetadataUpdated (versioned:false) but
    # have no MetaVersion/alias — reported separately so the route stamps the
    # ``versioned: false`` audit signal on their event.
    non_versioned_namespaces: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.updated_core is not None


def _materialize_flat_namespace(
    repo, *, tenant_id: str, asset_id: str, namespace: str, flat_value, core: dict, now: str
) -> dict:
    """Lazy migration: turn an existing flat namespace value into ``VERSION#1``.

    Re-entrant by design: a crash between the version put and
    the alias write must not brick the namespace, so the put is
    ``if_exists_ok=True`` — the mirror==production invariant makes the skip safe.
    Returns the migrated alias state.
    """
    repo.put_meta_version(
        tenant_id,
        asset_id,
        namespace,
        {
            "version": 1,
            "value": flat_value,
            "origin": "migration",
            "created_by": core.get("updated_by") or core.get("created_by") or "system",
            "created_at": core.get("updated_at") or now,
        },
        if_exists_ok=True,
    )
    if _conditional_repo(repo):
        # Conditional on no newer `latest`: a concurrent first write may already
        # have materialized and moved past VERSION#1.
        repo.advance_meta_alias(
            tenant_id, asset_id, namespace, version=1, slot="production", updated_at=now
        )
        return repo.get_meta_alias(tenant_id, asset_id, namespace) or {}
    return repo.update_meta_alias(
        tenant_id,
        asset_id,
        namespace,
        {"production": 1, "latest": 1, "updated_at": now},
    )


_PROVENANCE_FIELDS = (
    "origin",
    "created_by",
    "created_by_type",
    "created_by_run_id",
    # The producing pipeline execution. Readers resolve it to the pipeline's
    # friendly name; without it the only attribution for a pipeline write is a
    # node-run UUID that no read API can name.
    "execution_id",
    # The ONE provenance stamp (contract `provenance`): actor, verified writer run
    # and the list of generation contributions — the whole of "which prompt/model
    # produced this value", snapshotted at write time.
    "provenance",
    "confidence",
)

#: The four actor types a version can be attributed to. ``workflow``
#: is derived from run provenance; the other three come from the middleware's
#: ``principal_type`` claim — never from a request body.
VALID_ACTOR_TYPES = ("user", "api_key", "service", "workflow")


def derive_typed_actor(
    *,
    principal_type: str | None,
    principal_id: str | None,
    user_id: str | None,
    run_id: str | None,
) -> tuple[str, str]:
    """R6: ``(created_by_type, created_by)`` from the AUTHENTICATED context.

    Replaces the overloaded ``principal = created_by_run_id or ctx.user_id or
    "system"`` — one untyped string that could not distinguish an API key from
    a user, or a service from either. Rules:

    * a run id present ⇒ ``("workflow", run_id)`` — the run is the author and
      ``created_by_run_id`` carries the same id;
    * otherwise the context's ``principal_type`` (``user`` / ``api_key`` /
      ``service``; anything unknown degrades to ``user``) with the principal id
      (``principal_id``, falling back to ``user_id``, then ``"system"``).

    Identity is NEVER body-supplied: callers pass context values plus
    the (verified-elsewhere) run id — a body that could assert its own actor
    would be a spoofing primitive.
    """
    if run_id:
        return "workflow", run_id
    ptype = principal_type if principal_type in ("user", "api_key", "service") else "user"
    return ptype, (principal_id or user_id or "system")


def project_version_record(row: dict) -> dict:
    """Public projection of a MetaVersion row (no PK/SK/entity_type/tenant leakage).

    ``version`` is coerced to int and ``confidence`` to float — DynamoDB hands
    back ``Decimal`` and the API boundary should not depend on serializer
    defaults for numeric fidelity.
    """
    return {
        "version": int(row.get("version", 0)),
        "value": row.get("value"),
        "origin": row.get("origin"),
        "created_by": row.get("created_by"),
        "created_by_type": row.get("created_by_type"),
        "created_by_run_id": row.get("created_by_run_id"),
        "execution_id": row.get("execution_id"),
        "provenance": row.get("provenance"),
        "confidence": float(row["confidence"]) if row.get("confidence") is not None else None,
        "created_at": row.get("created_at"),
    }


def resolve_metadata_read(repo, *, tenant_id: str, asset_id: str) -> dict | None:
    """Assemble the one-call metadata read.

    Returns None when the asset does not exist. Otherwise:

    - ``metadata``: the ``META#CORE`` mirror. The mirror IS the production
      value for every patch-written namespace (the dual-home invariant)
      and is *more* current for worker-drifted namespaces (technical worker
      merges land in the mirror first and are absorbed into the next version).
      An alias-sourced value would regress those worker fields, so the mirror
      stays the value source; candidate separation is structural — candidate
      writes never touch the mirror.
    - ``namespaces``: one entry per namespace (union of mirror + alias rows,
      sorted) with version metadata from the alias row and provenance from the
      production ``MetaVersion`` record. Mirror-only namespaces degrade
      honestly (``activeVersion: None, versionCount: 0, provenance: None``).
      Shaped as a LIST, not a map — user namespace ids must never pass through
      the camelCase boundary converter as dict keys.
    - ``schemas`` / ``compliance_status`` / ``validation_errors``: as stored.

    Per-namespace ``compliance_status`` derives from pinning: a namespace that
    is a pinned schema id carries the asset-level status, anything else is
    ``unvalidated`` (no per-namespace compliance storage exists yet).
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        return None

    mirror: dict = core.get("metadata") or {}
    aliases = {a.get("namespace"): a for a in repo.list_meta_aliases(tenant_id, asset_id)}
    pinned = {s.get("schema_id") for s in core.get("schemas", []) if isinstance(s, dict)}
    asset_compliance = core.get("compliance_status", ComplianceStatus.UNVALIDATED.value)

    namespaces: list[dict] = []
    for ns in sorted(set(mirror) | set(aliases)):
        alias = aliases.get(ns)
        entry: dict = {
            "namespace": ns,
            "active_version": None,
            "version_count": 0,
            "candidate_version": None,
            "provenance": None,
            "updated_at": None,
            "compliance_status": asset_compliance
            if ns in pinned
            else (ComplianceStatus.UNVALIDATED.value),
        }
        if alias is not None:
            production = alias.get("production")
            candidate = alias.get("candidate")
            entry["active_version"] = int(production) if production is not None else None
            entry["version_count"] = int(alias.get("latest") or 0)
            # Candidate slot: powers the ⚠ Review banner — a parked
            # gate-held version awaiting promote.
            entry["candidate_version"] = int(candidate) if candidate is not None else None
            entry["updated_at"] = alias.get("updated_at")
            # Attribute the version the reader is actually looking at: the
            # production value when one is promoted, otherwise the parked
            # candidate. Previously only production carried provenance, so a
            # pipeline-written namespace awaiting review showed "⚠ Candidate v1
            # in review" with no author, run or timestamp — the reviewer could
            # not tell what produced the thing they were being asked to approve.
            # ``provenance_version`` states WHICH version the attribution
            # describes so candidate attribution is never read as the live
            # value's. Values never ride along (only _PROVENANCE_FIELDS).
            provenance_version = production if production is not None else candidate
            if provenance_version is not None:
                record = repo.get_meta_version(tenant_id, asset_id, ns, int(provenance_version))
                if record is not None:
                    projected = project_version_record(record)
                    entry["provenance"] = {
                        k: projected[k] for k in _PROVENANCE_FIELDS if projected.get(k) is not None
                    }
                    entry["provenance"]["created_at"] = projected["created_at"]
                    entry["provenance"]["version"] = int(provenance_version)
                    entry["provenance"]["state"] = (
                        "production" if production is not None else "candidate"
                    )
        namespaces.append(entry)

    return {
        "metadata": mirror,
        "namespaces": namespaces,
        "schemas": core.get("schemas", []),
        "compliance_status": asset_compliance,
        "validation_errors": core.get("validation_errors", []),
    }


def _diff_values(old_value: Any, new_value: Any) -> list[dict]:
    """Field-level diff of two namespace values → contracts/metadata-diff changes.

    Both values are treated as flat field maps (the metadata namespace shape).
    Emits ``{field, change: added|removed|modified, oldValue?, newValue?}`` per
    field that differs (the metadata-diff document). Non-dict values (a scalar
    namespace value) diff as a single ``<root>`` field.
    """
    old_map = old_value if isinstance(old_value, dict) else {"<root>": old_value}
    new_map = new_value if isinstance(new_value, dict) else {"<root>": new_value}
    changes: list[dict] = []
    for key in sorted(set(old_map) | set(new_map)):
        in_old = key in old_map
        in_new = key in new_map
        if in_old and not in_new:
            changes.append({"field": key, "change": "removed", "oldValue": old_map[key]})
        elif in_new and not in_old:
            changes.append({"field": key, "change": "added", "newValue": new_map[key]})
        elif old_map[key] != new_map[key]:
            changes.append(
                {
                    "field": key,
                    "change": "modified",
                    "oldValue": old_map[key],
                    "newValue": new_map[key],
                }
            )
    return changes


def diff_namespace_versions(
    repo, *, tenant_id: str, asset_id: str, namespace: str, from_version: int, to_version: int
) -> dict:
    """Assemble the contracts/metadata-diff document for two versions.

    Returns ``{namespace, fromVersion, toVersion, changes: [...]}`` where each
    change carries field VALUES — so the route gates this read behind the
    ``write``/``promote``/``rollback`` grant. Asset-whole only here;
    segment-grain diff ships later.

    Raises:
        ValueError: asset core absent, or either version not found ("not found"
            in the message — the route maps it to 404).
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise ValueError(f"Asset {asset_id} not found")

    from_record = repo.get_meta_version(tenant_id, asset_id, namespace, from_version)
    if from_record is None:
        raise ValueError(
            f"Metadata version {namespace}#{from_version} not found on asset {asset_id}"
        )
    to_record = repo.get_meta_version(tenant_id, asset_id, namespace, to_version)
    if to_record is None:
        raise ValueError(f"Metadata version {namespace}#{to_version} not found on asset {asset_id}")

    return {
        "namespace": namespace,
        "fromVersion": from_version,
        "toVersion": to_version,
        "changes": _diff_values(from_record.get("value"), to_record.get("value")),
    }


def _resolve_gate_cfg(resolver: WriteModeResolver, core: dict, namespace: str) -> dict:
    """Resolve a namespace's gate config; resolution errors fail closed."""
    try:
        return resolver.resolve(core.get("schemas", []), namespace) or {}
    except Exception:  # unresolvable config → fail closed to candidate
        return {"write_mode": None}


def _versioning_disabled(gate_cfg: dict) -> bool:
    """Whether the namespace config disables versioning.

    ``versioning_enabled`` is surfaced by the namespace-config resolver; absent
    (older resolvers / the binding stub) it defaults to ``True`` so the versioned
    plane stays the default. Only an explicit ``False`` degrades to simple write.
    """
    return gate_cfg.get("versioning_enabled") is False


def _conditional_repo(repo) -> bool:
    """Whether ``repo`` offers the conditional mirror and alias primitives.

    The DynamoDB repository does. In-memory test fakes that predate them fall
    back to the old unconditional sequence, which is safe single-threaded.
    """
    return callable(getattr(repo, "advance_meta_alias", None)) and callable(
        getattr(repo, "set_meta_mirror", None)
    )


def _write_mirror(
    repo, *, tenant_id: str, asset_id: str, mirror: dict, metadata: dict, core_updates: dict
) -> dict:
    """Write ``mirror`` (namespace → value) into META#CORE plus top-level updates.

    One nested path per namespace, so a concurrent writer on another namespace
    is never reverted. ``metadata`` is the caller's working copy; it is updated
    for the response and for the legacy fallback.
    """
    metadata.update(mirror)
    if _conditional_repo(repo):
        return repo.set_meta_mirror(tenant_id, asset_id, mirror, core_updates)
    return repo.update_meta_core(tenant_id, asset_id, {"metadata": metadata, **core_updates})


#: Alias advance outcome for a version that a newer one already replaced.
ADVANCE_SUPERSEDED = "superseded"


def _simple_write_namespace(
    *,
    namespace: str,
    new_value,
    metadata: dict,
    force_candidate: bool,
) -> None:
    """Non-versioned write: mirror the field, no MetaVersion/alias/gate.

    ``versioningEnabled=false`` degrades the write *inside* the gate path to a
    plain mirror field write — no immutable version, no alias, no gate outcome.
    A dry-run/test write (``force_candidate``) is rejected: there is no candidate
    slot to hold it. Grants + editability were already enforced upstream.

    Mutates ``metadata`` in place (the caller persists the mirror). Raises
    :class:`NonVersionedDryRunRejected` for a forced-candidate write.
    """
    if force_candidate:
        raise NonVersionedDryRunRejected(namespace)
    metadata[namespace] = new_value


def _write_namespace_version(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    new_value,
    core: dict,
    metadata: dict,
    now: str,
    created_by: str,
    gate_cfg: dict,
    compliance_for_gate: str,
    created_by_type: str = "user",
    run_id: str | None = None,
    execution_id: str | None = None,
    confidence: float | None = None,
    force_candidate: bool = False,
    forced_outcome: str | None = None,
    provenance: dict | None = None,
    mirror_core_updates: dict | None = None,
    expected_production: int | None = None,
    observed: dict | None = None,
) -> tuple[int, str, str]:
    """The ONE versioned-write core: migrate → gate → append → alias.

    Shared by the user path (``apply_metadata_patch``), the system path
    (``record_system_namespace_write``) and the migration path
    (``record_migration_namespace_write``) so migration/gate/append logic
    cannot drift. Stamps run provenance (``created_by_run_id`` / the ``provenance``
    stamp / ``confidence``) when the writer reports it; ``confidence`` also feeds the
    gate. ``force_candidate`` is the trust-boundary override: an
    unverified / test / draft producing run must never
    advance production, whatever the namespace's write mode says.

    ``forced_outcome`` is the migration gate-BYPASS: a system-
    attributed migration write already validated against a pinned artifact and
    must land at ``production`` regardless of the namespace's write mode, so the
    gate is skipped entirely (``resolve_gate_outcome`` is NOT consulted). This
    is a system write with the gate skipped — NOT a new persistence path.

    The alias move is conditional (never backwards). With the DynamoDB
    repository a ``production`` outcome also writes this namespace's mirror
    value, plus ``mirror_core_updates``, in the same transaction; with a legacy
    repository the caller still writes the mirror. Returns ``(version, outcome,
    advance)`` where ``advance`` is ``"advanced"``, ``"slot_only"`` or
    :data:`ADVANCE_SUPERSEDED` (a newer version already holds the slot: this one
    is history only, and the mirror was not touched).

    ``expected_production`` makes the write conditional on the production version the
    caller read (0 = none): a mismatch raises :class:`MetadataVersionConflict`
    before anything is appended, and the alias move is conditioned on it, so a
    concurrent write cannot be overwritten with a value merged from older data.
    ``observed``, when given, receives ``from_version`` (production before this write).
    """
    if forced_outcome is not None:
        # Migration write — bypass the write-mode gate entirely.
        outcome = forced_outcome
    else:
        outcome = resolve_gate_outcome(
            gate_cfg.get("write_mode"),
            compliance_status=compliance_for_gate,
            confidence=confidence,
            confidence_threshold=gate_cfg.get("confidence_threshold"),
            require_compliant=gate_cfg.get("require_compliant", True),
            dry_run=force_candidate,
            # Four-eyes must hold on the WRITE too. ``promote_or_rollback``
            # below rejects an author promoting their own version, but that gate is
            # unreachable if the write itself already landed production — the author
            # would simply never promote.
            require_distinct_promoter=bool(gate_cfg.get("require_distinct_promoter")),
        )

    alias = repo.get_meta_alias(tenant_id, asset_id, namespace)
    if alias is None and metadata.get(namespace) is not None:
        alias = _materialize_flat_namespace(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            namespace=namespace,
            flat_value=metadata[namespace],
            core=core,
            now=now,
        )

    previous = (alias or {}).get("production")
    previous_n = int(previous) if previous is not None else 0
    if observed is not None:
        observed["from_version"] = previous_n or None
    if expected_production is not None and previous_n != int(expected_production):
        raise MetadataVersionConflict(namespace, int(expected_production), previous_n)

    next_n = int((alias or {}).get("latest") or 0) + 1
    record: dict = {
        "value": new_value,
        "origin": "write",
        "created_by": created_by,
        # Typed actor: user | api_key | service | workflow — derived from
        # the authenticated context (or run provenance), never a request body.
        "created_by_type": (created_by_type if created_by_type in VALID_ACTOR_TYPES else "user"),
        "created_at": now,
    }
    if run_id is not None:
        record["created_by_run_id"] = run_id
    # The producing pipeline EXECUTION, stamped so a reader can attribute the
    # write to a friendly pipeline name. ``created_by_run_id`` is a *node* run
    # id, which no read-side API can turn into a pipeline name; the execution id
    # resolves through the existing executions read. It costs nothing extra to
    # capture: the write path already resolves it while verifying the run's
    # test/draft binding for the gate. Only the stable ID is stored — never the
    # pipeline's display name, which would go stale on rename.
    if execution_id is not None:
        record["execution_id"] = execution_id
    if provenance:
        record["provenance"] = provenance
    if confidence is not None:
        record["confidence"] = confidence
    next_n = _append_version_with_retry(
        repo,
        tenant_id=tenant_id,
        asset_id=asset_id,
        namespace=namespace,
        record=record,
        first_n=next_n,
    )

    slot = "production" if outcome == OUTCOME_PRODUCTION else "candidate"
    if _conditional_repo(repo):
        conditional = (
            {"expected_production": previous_n}
            if expected_production is not None and slot == "production"
            else {}
        )
        try:
            advance = repo.advance_meta_alias(
                tenant_id,
                asset_id,
                namespace,
                version=next_n,
                slot=slot,
                updated_at=now,
                mirror_value=new_value if slot == "production" else None,
                core_updates=mirror_core_updates,
                **conditional,
            )
        except _alias_moved_error() as exc:
            current = (repo.get_meta_alias(tenant_id, asset_id, namespace) or {}).get("production")
            raise MetadataVersionConflict(
                namespace, previous_n, int(current) if current is not None else 0
            ) from exc
        if advance == "superseded":
            logger.info(
                "Metadata version superseded before its alias moved",
                extra={"asset_id": asset_id, "namespace": namespace, "version": next_n},
            )
        return next_n, outcome, advance
    repo.update_meta_alias(
        tenant_id, asset_id, namespace, {slot: next_n, "latest": next_n, "updated_at": now}
    )
    return next_n, outcome, "advanced"


def _alias_moved_error() -> type[Exception]:
    """The repository's "production moved under an expected-version write" error.

    Imported lazily: the domain layer does not import infra at module load, and test
    fakes without the conditional primitive never raise it.
    """
    try:
        from infra.repositories import MetaAliasMoved
    except ImportError:  # pragma: no cover - infra always present in the Lambda
        return MetadataVersionConflict
    return MetaAliasMoved


#: Attempts to allocate a version number before giving up with a 409. Each retry
#: re-reads the alias, so two writers racing for the same ``n`` both land, and an
#: orphan ``VERSION#n`` left by a crash between append and alias repoint is
#: skipped instead of wedging the namespace forever.
_VERSION_ALLOC_ATTEMPTS = 4


def _is_version_conflict(exc: ValueError) -> bool:
    """The repository's conflict contract: a ``ValueError`` whose message starts
    with ``Conflict:`` (``WriteConflict`` in production, bare ``ValueError`` in
    the test fakes). Anything else is a genuine failure and propagates."""
    return str(exc).startswith("Conflict:")


def _append_version_with_retry(
    repo, *, tenant_id: str, asset_id: str, namespace: str, record: dict, first_n: int
) -> int:
    """Append ``record`` as the next version, re-allocating ``n`` on collision.

    Returns the version number that was written. On a collision the alias is
    re-read and the next attempt uses ``max(alias.latest, colliding_n) + 1``:
    a concurrent writer that already repointed the alias moves us past it, and
    an orphan version (append landed, alias repoint did not) is stepped over
    rather than collided with again on every subsequent write.
    """
    next_n = first_n
    last_exc: ValueError | None = None
    for _attempt in range(_VERSION_ALLOC_ATTEMPTS):
        record["version"] = next_n
        try:
            repo.put_meta_version(tenant_id, asset_id, namespace, record)
        except ValueError as exc:
            if not _is_version_conflict(exc):
                raise
            last_exc = exc
            alias = repo.get_meta_alias(tenant_id, asset_id, namespace) or {}
            next_n = max(int(alias.get("latest") or 0), next_n) + 1
            continue
        return next_n
    raise last_exc  # type: ignore[misc]  # loop ran at least once


def record_system_namespace_write(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    value,
    principal: str,
    created_by_type: str | None = None,
    run_id: str | None = None,
    execution_id: str | None = None,
    provenance: dict | None = None,
    confidence: float | None = None,
    write_mode_resolver: WriteModeResolver | None = None,
    force_candidate: bool = False,
    write_mode_override: str | None = None,
    override_grants: Callable[[], list[Any]] | None = None,
) -> dict:
    """Versioned write for system/pipeline writers.

    The pipeline counterpart of ``apply_metadata_patch``: REPLACE semantics
    (system writers own their namespace's full value — a re-probe must not
    keep stale keys), run provenance stamped onto the version, node-reported
    ``confidence`` fed to the gate (compliance for the gate = the core's
    CURRENT status; system writes are not schema-scoped user patches), and —
    the founding constraint of the technical worker — the core update NEVER
    touches ``compliance_status`` / ``validation_errors``.

    ``force_candidate`` (trust boundary): the
    route sets it when the producing run is unverified / test / draft — the
    write is then held candidate regardless of write mode or override.
    ``write_mode_override`` applies caller-precedence (namespace default
    ← caller override), authorized by
    :func:`~domain.metadata_enforcement.authorize_write_mode_override`: tightening
    is free, loosening needs the caller's ``promote`` grant, read through
    ``override_grants`` (no reader means no loosening). Unknown values are
    ignored in favor of the namespace default, and an unresolvable namespace
    config takes no override at all, so the write stays held.

    Returns ``{"namespace", "version", "state", "compliance_status",
    "effective_write_mode", "gate_reason"}`` — ``compliance_status`` is the
    core's current value so callers can stamp events without a second core
    read.

    Raises:
        ValueError: asset core not found ("not found" — callers skip/404).
        WriteModeOverrideDenied: a loosening override without ``promote``
            (403); nothing is written.
        MetadataTooLarge: the value or the resulting mirror exceeds its budget
            (413); nothing is written.
    """
    resolver = write_mode_resolver or _DEFAULT_WRITE_MODE_RESOLVER
    # Before the core read, so a placeholder namespace is refused on a missing asset
    # too — the two failures have different fixes and must not mask each other.
    assert_namespace_resolved(namespace)
    if namespace == BASE_NAMESPACE:
        # The fixed model: BaseMetadataInvalid (a ValueError) is answered 422 by the route.
        value = normalize_base_fields(value)
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise ValueError(f"Asset {asset_id} not found")
    if namespace == BASE_NAMESPACE:
        # A field the write does not name keeps its current value, as on
        # PATCH /assets/{id}/base: a pipeline that writes a description must not
        # erase the asset's tags (descriptive.base holds both).
        value = {**base_value(core), **value}

    gate_cfg = _resolve_gate_cfg(resolver, core, namespace)
    # A degraded config (write_mode None) already fails closed to candidate; an
    # override must not lift that, so it is not consulted at all.
    if gate_cfg.get("write_mode") is not None:
        effective_override = authorize_write_mode_override(
            write_mode_override,
            policy_mode=gate_cfg.get("write_mode"),
            namespace=namespace,
            grants=override_grants or (lambda: []),
            tenant_id=tenant_id,
        )
        if effective_override is not None:
            gate_cfg = {**gate_cfg, "write_mode": effective_override}
    # Before anything is written: an oversized value would otherwise land its
    # version and alias and then fail the mirror update, leaving orphans.
    assert_metadata_fits(core, {namespace: value})
    now = utc_iso()
    metadata = dict(core.get("metadata") or {})

    # VersioningEnabled=false degrades to a simple mirror write inside
    # the gate path. A force_candidate (unverified/test/draft) system write has
    # no candidate slot on a non-versioned namespace → rejected.
    if _versioning_disabled(gate_cfg):
        _simple_write_namespace(
            namespace=namespace,
            new_value=value,
            metadata=metadata,
            force_candidate=force_candidate,
        )
        _write_mirror(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            mirror={namespace: value},
            metadata=metadata,
            core_updates={"updated_by": principal, "updated_at": now},
        )
        return {
            "namespace": namespace,
            "version": None,
            "state": "production",
            "compliance_status": core.get("compliance_status", "unvalidated"),
            "effective_write_mode": gate_cfg.get("write_mode"),
            "gate_reason": "non_versioned_simple_write",
            "versioned": False,
        }

    core_updates = {"updated_by": principal, "updated_at": now}
    observed: dict = {}
    next_n, outcome, advance = _write_namespace_version(
        repo,
        tenant_id=tenant_id,
        asset_id=asset_id,
        namespace=namespace,
        new_value=value,
        core=core,
        metadata=metadata,
        now=now,
        created_by=principal,
        gate_cfg=gate_cfg,
        compliance_for_gate=core.get("compliance_status", "unvalidated"),
        # Absent an explicit type, a run-id write is a workflow's and anything
        # else keeps the legacy "user" attribution.
        created_by_type=created_by_type or ("workflow" if run_id else "user"),
        run_id=run_id,
        execution_id=execution_id,
        provenance=provenance,
        confidence=confidence,
        force_candidate=force_candidate,
        mirror_core_updates=core_updates,
        observed=observed,
    )

    if outcome == OUTCOME_PRODUCTION and not _conditional_repo(repo):
        _write_mirror(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            mirror={namespace: value},
            metadata=metadata,
            core_updates=core_updates,
        )

    if advance == ADVANCE_SUPERSEDED:
        gate_reason = "superseded_by_newer_version"
    elif force_candidate:
        gate_reason = "forced_candidate:unverified_or_test_run"
    elif outcome == OUTCOME_PRODUCTION:
        gate_reason = "gate_pass"
    else:
        gate_reason = "gate_hold"

    return {
        "namespace": namespace,
        "version": next_n,
        "from_version": observed.get("from_version"),
        "state": outcome,
        "compliance_status": core.get("compliance_status", "unvalidated"),
        "effective_write_mode": gate_cfg.get("write_mode"),
        "gate_reason": gate_reason,
        "versioned": True,
        # Present only when a newer version replaced this one before its alias moved.
        **({"superseded": True} if advance == ADVANCE_SUPERSEDED else {}),
    }


def record_migration_namespace_write(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    value,
    principal: str,
    migration_id: str,
) -> dict:
    """Versioned migration write — a system write with the gate BYPASSED.

    A schema migration re-writes existing metadata to conform to a new major.
    Its values were already validated against the migration's PINNED compiled
    artifact by the caller (the internal batch route), so this reuses the exact
    version/alias mechanics of ``record_system_namespace_write`` but:

    * **bypasses the write-mode gate** (``forced_outcome=production``): the write
      always lands production regardless of the namespace's write mode —
      ``resolve_gate_outcome`` is never consulted;
    * is **system-attributed** to the migration's initiating principal
      (``principal`` = the migration record's initiator), with ``migration_id``
      stamped onto the version's provenance for audit continuity.

    Non-versioned namespaces degrade to a simple mirror write, same as the
    system path (a migration write is never a dry-run).

    Returns the same shape as ``record_system_namespace_write``. Raises
    ``ValueError`` when the asset core is absent (caller records a per-asset
    failure and continues the batch).
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise ValueError(f"Asset {asset_id} not found")
    assert_metadata_fits(core, {namespace: value})

    now = utc_iso()
    metadata = dict(core.get("metadata") or {})

    # The migration write bypasses the gate; gate_cfg is only consulted for the
    # versioning-enabled flag (a structural namespace property, not a gate
    # decision). Resolve it WITHOUT a WriteModeResolver so no gate/resolver call
    # is made on this path (gate not consulted).
    versioning_enabled = (
        (core.get("metadata_config") or {}).get(namespace, {}).get("versioning_enabled", True)
    )

    core_updates = {"updated_by": principal, "updated_at": now}
    if versioning_enabled is False:
        _write_mirror(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            mirror={namespace: value},
            metadata=metadata,
            core_updates=core_updates,
        )
        return {
            "namespace": namespace,
            "version": None,
            "state": "production",
            "compliance_status": core.get("compliance_status", "unvalidated"),
            "effective_write_mode": "migration_bypass",
            "gate_reason": "migration_non_versioned_simple_write",
            "versioned": False,
            "migration_id": migration_id,
        }

    next_n, outcome, advance = _write_namespace_version(
        repo,
        tenant_id=tenant_id,
        asset_id=asset_id,
        namespace=namespace,
        new_value=value,
        core=core,
        metadata=metadata,
        now=now,
        created_by=principal,
        mirror_core_updates=core_updates,
        gate_cfg={},
        compliance_for_gate=core.get("compliance_status", "unvalidated"),
        # Migration writes are performed by platform machinery on the
        # initiator's behalf: created_by stays the initiating principal (audit
        # continuity), the TYPE records what actually wrote.
        created_by_type="service",
        run_id=None,
        # A migration is platform machinery acting for the initiator: origin
        # system, actor the migration service; no model contributed.
        provenance=provenance_contract.stamp(
            origin=provenance_contract.ORIGIN_SYSTEM,
            actor=provenance_contract.ref("service", "schema-migration"),
            written_at=utc_iso(),
        ),
        confidence=None,
        force_candidate=False,
        forced_outcome=OUTCOME_PRODUCTION,
    )

    # Gate-bypassed migration write always lands production → advance the mirror
    # (inside the alias transaction with the DynamoDB repository).
    if not _conditional_repo(repo):
        _write_mirror(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            mirror={namespace: value},
            metadata=metadata,
            core_updates=core_updates,
        )

    return {
        "namespace": namespace,
        "version": next_n,
        "state": outcome,
        "compliance_status": core.get("compliance_status", "unvalidated"),
        "effective_write_mode": "migration_bypass",
        "gate_reason": (
            "superseded_by_newer_version"
            if advance == ADVANCE_SUPERSEDED
            else "migration_gate_bypass"
        ),
        "versioned": True,
        # Present only when a newer version replaced this one before its alias moved.
        **({"superseded": True} if advance == ADVANCE_SUPERSEDED else {}),
        "migration_id": migration_id,
    }


def repoint_production(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    n: int,
    user_id: str,
    action: str,
    require_distinct_promoter: bool = False,
) -> dict:
    """Promote or roll back: repoint the ``production`` alias to version ``n``.

    Pointer move only — no new version record, ``latest`` untouched (the next
    write still appends above the full history; never "truncate"). Promote
    additionally clears the ``candidate`` slot when it was exactly the promoted
    version (equality-guarded: promoting an older version leaves a parked
    candidate for its reviewer). The ``META#CORE.metadata`` mirror follows
    production (dual-home invariant); ``compliance_status``/``validation_errors``
    are NOT recomputed — the promoted value was validated when written, and
    asset-level compliance keeps describing the last validated write.

    Write order: alias repoint → mirror update. A crash between the two heals
    on retry (repointing to the same ``n`` is idempotent).

    Returns:
        ``{"from_version": int | None, "to_version": n, "value": <ns value>}``.

    Raises:
        ValueError: asset, namespace, or version ``n`` not found ("not found"
            in the message — routes map it to 404).
    """
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise ValueError(f"Asset {asset_id} not found")

    version = repo.get_meta_version(tenant_id, asset_id, namespace, n)
    if version is None:
        raise ValueError(f"Metadata version {namespace}#{n} not found on asset {asset_id}")

    # Four-eyes check: when the namespace opts into requireDistinctPromoter,
    # the promoting principal must differ from the candidate version's author.
    # Self-promotion is otherwise first-class (permission-based) — this fires
    # only under the opt-in flag, and only for promote (a rollback to a prior
    # production version is not a review-then-promote-own-output action).
    if require_distinct_promoter and action == "promote":
        author = version.get("created_by")
        if author is not None and author == user_id:
            raise DistinctPromoterRequired(namespace, n, str(author))

    alias = repo.get_meta_alias(tenant_id, asset_id, namespace) or {}
    prior = alias.get("production")
    from_version = int(prior) if prior is not None else None

    now = utc_iso()
    alias_updates: dict = {"production": n, "updated_at": now}
    candidate = alias.get("candidate")
    if action == "promote" and candidate is not None and int(candidate) == n:
        alias_updates["candidate"] = None  # consumed by this promote (REMOVE)

    metadata = dict(core.get("metadata") or {})
    metadata[namespace] = version.get("value")

    # The alias repoint AND the META#CORE mirror update land in ONE
    # transaction (dual-home invariant — a reader must never see the alias moved
    # without the mirror following, or vice versa). The move is conditioned on
    # the production (and, when clearing it, candidate) version read above, so a
    # concurrent promote, rollback or new candidate is a 409 instead of a silent
    # overwrite, and only this namespace's mirror entry is written. A repo
    # without the primitive (older fakes) falls back to the two-write sequence.
    repoint_atomic = getattr(repo, "repoint_alias_and_mirror", None)
    if callable(repoint_atomic):
        repoint_atomic(
            tenant_id,
            asset_id,
            namespace,
            alias_updates=alias_updates,
            core_updates={"updated_by": user_id, "updated_at": now},
            mirror_value=version.get("value"),
            expected_production=from_version,
            expected_candidate=int(candidate) if "candidate" in alias_updates else None,
        )
    else:
        repo.update_meta_alias(tenant_id, asset_id, namespace, alias_updates)
        repo.update_meta_core(
            tenant_id,
            asset_id,
            {"metadata": metadata, "updated_by": user_id, "updated_at": now},
        )

    return {"from_version": from_version, "to_version": n, "value": version.get("value")}


def apply_metadata_patch(
    repo,
    *,
    tenant_id: str,
    asset_id: str,
    patch: dict,
    user_id: str,
    created_by_type: str = "user",
    validator: MetadataValidator | None = None,
    write_mode_resolver: WriteModeResolver | None = None,
    grants: list[Any] | None = None,
    resource_tenant_id: str | None = None,
    grant_tenant_id: str | None = None,
    capabilities_by_namespace: dict[str, dict] | None = None,
    scope: str = "asset",
    expected_versions: dict[str, int] | None = None,
) -> MetadataResult:
    """Validate + persist a schema-scoped metadata patch (versioned, gate-aware).

    Enforcement order, server-side, per-write-form: **validate →
    editability → grants → gate**.

    * **validate**: the compiled-schema ``validator`` runs first; a
      NON_COMPLIANT patch returns 422 with field-level errors, nothing persists.
    * **editability**: any patched field the compiled artifact marks
      ``editable=false`` (from ``capabilities_by_namespace``) is a field-level
      422 — floors are unoverridable, dry-run included.
    * **grants**: the principal must hold the ``write`` grant for
      each patched namespace (shared matcher, tenant-bound); otherwise
      :class:`MetadataGrantDenied` (the route maps it to 403). No grant list
      supplied (legacy/tests) skips the grant step.
    * **gate**: the shared write-mode gate routes each namespace to production
      or candidate; ``versioningEnabled=false`` degrades to a simple mirror
      write (no MetaVersion/alias) — a dry-run against such a namespace is
      rejected (:class:`NonVersionedDryRunRejected`).

    Per namespace: an existing flat value is lazily migrated to ``VERSION#1``
    (production-aliased) first, then the patched value is appended as a new
    immutable ``MetaVersion`` and routed through the shared write-mode gate:
    ``production`` outcomes repoint the ``production`` alias and
    update the ``META#CORE.metadata`` mirror (dual-home invariant — no API
    break); ``candidate`` outcomes park the version under the ``candidate``
    alias and leave production AND the mirror untouched, so production readers
    never see candidate data. Resolution errors and unknown modes fail closed
    to candidate; the absence of governance resolves to ``direct``.

    The merge base is the mirror, so fields written by direct-merge writers
    (technical worker) are absorbed into the new version, never dropped.

    ``META#CORE`` (mirror, ``compliance_status``, ``validation_errors``) is
    updated only when at least one namespace advanced to production — an
    all-candidate patch must not overwrite production compliance state.

    Caller must have confirmed the asset exists. On a non-compliant patch
    NOTHING is persisted (no versions, no aliases, no mirror) and
    ``updated_core`` is None (route returns 422).

    ``descriptive.base`` (description and tags) is checked against its fixed model
    (:mod:`domain.base_metadata`) and normalized, whatever is pinned. A namespace in
    ``expected_versions`` is written only if its production version is still the
    one given (:class:`MetadataVersionConflict` otherwise). Each result entry
    carries ``from_version``, the production version before the write.

    Raises:
        ValueError: asset core not found, or a concurrent same-version append
            collided (conflict — caller may retry).
        MetadataTooLarge: a merged value or the resulting mirror exceeds its
            budget (413); nothing is written.
    """
    validator = validator or _DEFAULT_VALIDATOR
    resolver = write_mode_resolver or _DEFAULT_WRITE_MODE_RESOLVER
    # Every targeted namespace must be a real name, not an unresolved
    # template placeholder. Ahead of validation because a placeholder namespace
    # validates clean (no applied schema matches it, so there is nothing to check)
    # and would then be minted as a namespace named after the token.
    for namespace in patch:
        assert_namespace_resolved(namespace)
    core = repo.find_meta_core(tenant_id, asset_id)
    if core is None:
        raise ValueError(f"Asset {asset_id} not found")

    # 1a. The asset's own base metadata has a fixed model; nothing pins it.
    if BASE_NAMESPACE in patch:
        try:
            patch = {**patch, BASE_NAMESPACE: normalize_base_fields(patch[BASE_NAMESPACE])}
        except ValueError as exc:
            return MetadataResult(
                compliance_status=ComplianceStatus.NON_COMPLIANT,
                validation_errors=getattr(exc, "errors", [{"message": str(exc)}]),
                updated_core=None,
            )

    # 1. VALIDATE — compiled-schema validation. 422, nothing persists.
    status, errors = validator.validate(core.get("schemas", []), patch)
    if status == ComplianceStatus.NON_COMPLIANT:
        return MetadataResult(compliance_status=status, validation_errors=errors, updated_core=None)

    # 2. EDITABILITY — field-level editable=false rejection. Floors
    #    are unoverridable; a locked field is a 422 exactly like validation.
    edit_errors = editability_errors(capabilities_by_namespace or {}, patch)
    if edit_errors:
        return MetadataResult(
            compliance_status=ComplianceStatus.NON_COMPLIANT,
            validation_errors=edit_errors,
            updated_core=None,
        )

    # 3. GRANTS — the principal must hold the write grant for every namespace
    #    Raises MetadataGrantDenied → 403 (nothing persists). A
    #    None grants list (legacy/tests) skips this step.
    if grants is not None:
        for namespace in patch:
            assert_write_grant(
                grants,
                namespace,
                grant_tenant_id=grant_tenant_id or tenant_id,
                resource_tenant_id=resource_tenant_id or tenant_id,
                scope=scope,
                action="write",
            )

    # 3b. SIZE — every merged value, and the mirror they produce together, must
    #     fit before any namespace is written (MetadataTooLarge → 413).
    merge_base = dict(core.get("metadata") or {})
    assert_metadata_fits(
        core,
        {
            namespace: (
                {**(merge_base.get(namespace) or {}), **fields}
                if isinstance(fields, dict)
                else fields
            )
            for namespace, fields in patch.items()
        },
    )

    now = utc_iso()
    metadata = dict(core.get("metadata") or {})
    created_versions: dict[str, int] = {}
    results: list[dict] = []
    production_namespaces: list[str] = []
    non_versioned_namespaces: list[str] = []
    #: Values written by the final core update: non-versioned namespaces, plus
    #: production values when the repo has no conditional alias primitive.
    simple_mirror: dict = {}

    for namespace, fields in patch.items():
        gate_cfg = _resolve_gate_cfg(resolver, core, namespace)
        base = metadata.get(namespace)
        new_value = {**(base or {}), **fields} if isinstance(fields, dict) else fields

        # 4. GATE — versioningEnabled=false degrades to a simple
        #    mirror write INSIDE the gate path (no MetaVersion/alias/gate). A
        #    user patch is never forced-candidate, so the dry-run rejection only
        #    fires on the system-envelope path; still routed through here so the
        #    branch is uniform (callers never branch around the gate).
        if _versioning_disabled(gate_cfg):
            _simple_write_namespace(
                namespace=namespace,
                new_value=new_value,
                metadata=metadata,
                force_candidate=False,
            )
            simple_mirror[namespace] = new_value
            production_namespaces.append(namespace)
            non_versioned_namespaces.append(namespace)
            results.append(
                {
                    "namespace": namespace,
                    "version": None,
                    "state": "production",
                    "write_mode": gate_cfg.get("write_mode"),
                    "versioned": False,
                }
            )
            continue

        observed: dict = {}
        next_n, outcome, advance = _write_namespace_version(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            namespace=namespace,
            new_value=new_value,
            core=core,
            metadata=metadata,
            now=now,
            created_by=user_id,
            gate_cfg=gate_cfg,
            compliance_for_gate=status.value,
            created_by_type=created_by_type,
            mirror_core_updates={"updated_by": user_id, "updated_at": now},
            expected_production=(expected_versions or {}).get(namespace),
            observed=observed,
        )
        superseded = advance == ADVANCE_SUPERSEDED
        if outcome == OUTCOME_PRODUCTION and not superseded:
            metadata[namespace] = new_value
            production_namespaces.append(namespace)
            if not _conditional_repo(repo):
                simple_mirror[namespace] = new_value
        created_versions[namespace] = next_n
        entry = {
            "namespace": namespace,
            "version": next_n,
            "from_version": observed.get("from_version"),
            "state": outcome,
            "write_mode": gate_cfg.get("write_mode"),
            "versioned": True,
        }
        if superseded:
            entry["superseded"] = True
        results.append(entry)

    if production_namespaces:
        # Versioned production values were written with their alias move; this
        # writes the non-versioned values (one path each) and the asset-level
        # compliance, and returns the current core.
        updated = _write_mirror(
            repo,
            tenant_id=tenant_id,
            asset_id=asset_id,
            mirror=simple_mirror,
            metadata=metadata,
            core_updates={
                "compliance_status": status.value,
                "validation_errors": errors,
                "updated_by": user_id,
                "updated_at": now,
            },
        )
    else:
        updated = core  # all-candidate patch: production state untouched

    return MetadataResult(
        compliance_status=status,
        validation_errors=errors,
        updated_core=updated,
        updated_namespaces=production_namespaces,
        created_versions=created_versions,
        results=results,
        non_versioned_namespaces=non_versioned_namespaces,
    )
