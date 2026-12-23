"""Entity-scope versioned metadata writes — the E1 engine, mirrored (parity with Assets).

The Entity scope owner's counterpart of ``assets.domain.metadata_service``. Two
write forms, one enforcement order: **validate → editability →
grants → gate**, server-side, per write form.

* **User patch** (``apply_metadata_patch``): a schema-scoped body — top-level
  keys are applied schema/namespace ids. The compiled-schema validator runs,
  then the editability floor, then the ``write`` grant per namespace, then the
  shared write-mode gate routes each namespace to production or candidate.
* **System write envelope** (``record_system_namespace_write``): REPLACE
  semantics (system writers own their namespace's full value), run provenance
  stamped onto the immutable MetaVersion, and the shared gate deciding
  ``production`` vs ``candidate``.

Every write is planned here and committed by ``EntityRepository.write_metadata``
in one transaction with its Activity row; a concurrent writer that moved the
namespace cancels it and the plan is redone. Metadata is not stored on ``CORE``:
readers assemble it from the alias rows.

Storage (zero-padded — see ``EntityRepository``), in the entity partition:

* ``META#V#{ns}#{n:012d}`` — immutable MetaVersion rows
* ``META#A#{ns}`` — alias row: ``production``/``candidate``/``latest`` plus a
  copy of the production value (non-versioned namespaces store only the value)

Gate config resolves from the namespace-config client (the
``NamespaceConfigWriteModeResolver`` adapter), which every caller passes; there is no
default. A namespace with no block is refused 422, a block with no usable major 422, and an
unavailable schema service 503, each before anything is written. An unknown write mode
fails closed to candidate. The
trust-boundary ``force_candidate`` override is applied by
the route when the producing run is unverified / test / draft.

``versioningEnabled=false`` degrades a write to a simple value write
on the alias row — no MetaVersion, no gate — while grants + editability still
apply; a dry-run/test write against such a namespace is rejected.

Pure domain code — no AWS imports.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from domain.activity import ActivityContext
from domain.metadata_enforcement import (
    MetadataGrantDenied,
    assert_write_grant,
    editability_errors,
)
from domain.metadata_models import ComplianceStatus
from domain.metadata_write import ANY_ALIAS, NO_LATEST, MetadataWrite
from domain.schema_validator import CompiledArtifact, capabilities_by_name
from domain.write_errors import VERSION_CONFLICT, ConditionFailed, EntityWriteError

from shared_utilities.metadata_gate import OUTCOME_PRODUCTION, resolve_gate_outcome
from shared_utilities.namespace_governance import (
    NamespaceNotGoverned,
    NamespaceNoUsableMajor,
    NamespaceWrongScope,
    require_scope,
)
from shared_utilities.schema_client import SchemaUnavailableError
from shared_utilities.time_utils import utc_iso

logger = logging.getLogger(__name__)

__all__ = [
    "MetadataValidator",
    "MetadataValidationFailed",
    "WriteModeResolver",
    "MetadataResult",
    "MetadataGrantDenied",
    "DistinctPromoterRequired",
    "NonVersionedDryRunRejected",
    "apply_metadata_patch",
    "record_system_namespace_write",
    "repoint_production",
    "diff_namespace_versions",
    "diff_values",
]

_VERSION_ALLOCATION_ATTEMPTS = 4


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


class MetadataValidationFailed(Exception):
    """A value written by a system writer failed its block (the route answers 422).

    Carries the field-level errors ``[{field, rule, message}]``; nothing was stored.
    """

    def __init__(self, errors: list[dict]) -> None:
        self.errors = errors
        super().__init__("; ".join(str(e.get("message")) for e in errors))


class MetadataValidator(Protocol):
    """Validates the values a write will store against each namespace's block."""

    def validate(
        self,
        bindings_by_namespace: dict[str, list[dict]],
        values: dict,
        *,
        sent_keys: dict[str, frozenset[str]] | None = None,
    ) -> tuple[ComplianceStatus, list[dict], dict[str, CompiledArtifact]]:
        """Check ``values`` (namespace -> the merged value to store).

        ``bindings_by_namespace[ns]`` is the namespace config's ``schema_bindings`` (the block
        and the newest live major). ``sent_keys`` names, per namespace that already holds a
        value, the keys the write sent: an error on another key is not this write's.

        Returns ``(compliance_status, validation_errors, artifacts)``; ``artifacts`` maps each
        checked namespace to the compiled artifact it was checked against.
        """
        ...


class WriteModeResolver(Protocol):
    """Resolves a namespace's write-mode gate config.

    Returns ``{"write_mode": "direct"|"gated"|"review", "confidence_threshold":
    float | None, "require_compliant": bool, "versioning_enabled"?: bool,
    "require_distinct_promoter"?: bool}``, or raises one of the namespace rule's three
    refusals (``NamespaceNotGoverned``, ``NamespaceNoUsableMajor``,
    ``SchemaUnavailableError``); the write is refused and nothing is stored.
    """

    def resolve(self, applied_schemas: list[dict], namespace: str) -> dict:
        """Return the gate config for one namespace."""
        ...


@dataclass
class MetadataResult:
    """Outcome of a user-patch metadata write. ``updated_entity`` is None when validation failed."""

    compliance_status: ComplianceStatus
    validation_errors: list[dict] = field(default_factory=list)
    updated_entity: dict | None = None
    updated_namespaces: list[str] = field(default_factory=list)
    created_versions: dict[str, int] = field(default_factory=dict)
    # Per-namespace gate outcomes:
    # [{"namespace", "version", "state": "production"|"candidate", "write_mode", "versioned"}]
    results: list[dict] = field(default_factory=list)
    # Namespaces written through the non-versioned simple-write path.
    non_versioned_namespaces: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.updated_entity is not None


# ---------------------------------------------------------------------------
# Gate config + versioning helpers
# ---------------------------------------------------------------------------


def _resolve_gate_cfg(resolver: WriteModeResolver, namespace: str) -> dict:
    """Resolve a namespace's gate config under the namespace rule.

    The three refusals pass through untouched (422 no block, 422 no usable major, 503 service
    unavailable). Any other exception from a resolver is an unreadable answer and becomes the
    503; a failed resolve never becomes a candidate write.

    An entity write to a namespace whose block is not scope ``entity`` is refused 422
    ``METADATA_NAMESPACE_WRONG_SCOPE``.
    """
    try:
        config = resolver.resolve([], namespace) or {}
    except (
        NamespaceNotGoverned,
        NamespaceNoUsableMajor,
        NamespaceWrongScope,
        SchemaUnavailableError,
    ):
        raise
    except Exception as exc:
        logger.warning("Namespace config resolver failed", exc_info=True)
        raise SchemaUnavailableError(
            f"The namespace config of '{namespace}' could not be resolved: {type(exc).__name__}"
        ) from exc
    require_scope(namespace, config, expected="entity")
    return config


def _bindings_of(gate_cfgs: dict[str, dict]) -> dict[str, list[dict]]:
    """Namespace -> the block binding its resolved config names (empty when none)."""
    return {ns: list(cfg.get("schema_bindings") or []) for ns, cfg in gate_cfgs.items()}


def _block_versions(artifacts: dict[str, CompiledArtifact]) -> dict[str, str]:
    """Namespace -> the full version of the artifact its value was checked against."""
    return {ns: a.resolved_version for ns, a in artifacts.items() if a.resolved_version}


def _versioning_disabled(gate_cfg: dict) -> bool:
    """Whether the namespace config disables versioning.

    ``versioning_enabled`` is surfaced by the namespace-config resolver; absent
    (a resolver that omits it) it defaults to ``True`` so the versioned
    plane stays the default. Only an explicit ``False`` degrades to simple write.
    """
    return gate_cfg.get("versioning_enabled") is False


def _simple_write(
    *, namespace: str, new_value, alias: dict | None, force_candidate: bool, now: str, by: str
) -> MetadataWrite:
    """Non-versioned write: the value lives on the alias row only.

    ``versioningEnabled=false`` degrades the write to a plain value write — no
    immutable version, no candidate slot, no gate outcome. A dry-run/test write
    (``force_candidate``) is rejected: there is nowhere to hold it.
    """
    if force_candidate:
        raise NonVersionedDryRunRejected(namespace)
    return MetadataWrite(
        namespace=namespace,
        alias={
            **{
                k: v
                for k, v in (alias or {}).items()
                if k not in ("production", "candidate", "latest")
            },
            "namespace": namespace,
            "versioned": False,
            "production_value": new_value,
            "updated_at": now,
            "updated_by": by,
        },
        expected_latest=ANY_ALIAS,
        details={"state": OUTCOME_PRODUCTION, "versioned": False},
    )


def _plan_namespace_version(
    *,
    namespace: str,
    new_value,
    alias: dict | None,
    now: str,
    created_by: str,
    gate_cfg: dict,
    compliance_for_gate: str,
    run_id: str | None = None,
    confidence: float | None = None,
    force_candidate: bool = False,
    execution_id: str | None = None,
    provenance: dict | None = None,
    latest: int | None = None,
    block_version: str | None = None,
) -> tuple[int, str, MetadataWrite]:
    """The ONE versioned-write planner: gate → next version → new alias.

    Shared by the user path (``apply_metadata_patch``) and the system path
    (``record_system_namespace_write``) so gate/append logic cannot drift. Stamps
    run provenance when the writer reports it; ``confidence`` also feeds the gate.
    ``force_candidate`` is the trust-boundary override: an unverified / test /
    draft producing run never advances production. Writes nothing; the caller
    commits the returned plan, and a concurrent writer that moved the alias cancels
    it so the caller re-plans. ``latest`` is the namespace's highest stored version
    (:func:`_latest_version`); without it the alias's ``latest`` is trusted. Returns
    ``(version, outcome, write)``.
    """
    outcome = resolve_gate_outcome(
        gate_cfg.get("write_mode"),
        compliance_status=compliance_for_gate,
        confidence=confidence,
        confidence_threshold=gate_cfg.get("confidence_threshold"),
        require_compliant=gate_cfg.get("require_compliant", True),
        dry_run=force_candidate,
        # Four-eyes must hold on the WRITE too, not only on promote —
        # a write that reaches production makes the promote gate unreachable.
        require_distinct_promoter=bool(gate_cfg.get("require_distinct_promoter")),
    )
    if latest is None:
        latest = int((alias or {}).get("latest") or 0)
    version = latest + 1
    record: dict = {
        "namespace": namespace,
        "value": new_value,
        "origin": "write",
        "created_by": created_by,
        "created_at": now,
    }
    # The full MAJOR.MINOR.PATCH of the artifact the value was checked against, beside the
    # value and never inside it.
    if block_version:
        record["block_version"] = block_version
    if run_id is not None:
        record["created_by_run_id"] = run_id
    # The producing pipeline EXECUTION — what a reader resolves to a pipeline name
    # and a canvas link (``created_by_run_id`` is a NODE run id no read API names).
    if execution_id is not None:
        record["execution_id"] = execution_id
    # The ONE provenance stamp: actor, verified writer run and the generation
    # contributions, snapshotted at write time.
    if provenance:
        record["provenance"] = provenance
    if confidence is not None:
        record["confidence"] = confidence

    new_alias = {
        **(alias or {}),
        "namespace": namespace,
        "latest": version,
        "candidate": version,
        "updated_at": now,
        "updated_by": created_by,
    }
    new_alias.pop("versioned", None)
    if outcome == OUTCOME_PRODUCTION:
        new_alias["production"] = version
        new_alias["production_value"] = new_value
    write = MetadataWrite(
        namespace=namespace,
        alias=new_alias,
        expected_latest=_expected_latest(alias),
        version=version,
        record=record,
        to_version=version,
        details={"state": outcome, "versioned": True},
    )
    return version, outcome, write


#: Builds a namespace change's domain events from its outcome:
#: ``{"namespace", "version", "state", "versioned", "compliance_status",
#: "gate_reason", "from_version", "to_version"}``. The events are committed with
#: the change and relayed; routes never publish them after the fact.
EventsFor = Callable[[dict[str, Any]], list[Any]]


def _attach_events(write: MetadataWrite, events_for: EventsFor | None, outcome: dict) -> None:
    write.events = list(events_for(outcome) or []) if events_for else []


def _is_concurrent_move(exc: ConditionFailed) -> bool:
    return exc.label.startswith(("version:", "alias:"))


def _raise_exhausted(exc: ConditionFailed, entity_id: str, attempt: int) -> None:
    """Re-raise a write's condition failure once retrying cannot help.

    A concurrent move that is still losing after the last attempt is a typed
    ``VERSION_CONFLICT`` (409, re-read and retry) rather than a bare
    ``ConditionFailed`` the API would answer with a 502.
    """
    if not _is_concurrent_move(exc):
        raise exc
    if attempt == _VERSION_ALLOCATION_ATTEMPTS:
        raise EntityWriteError(
            VERSION_CONFLICT, entity_id, details={"namespace": exc.label.split(":", 1)[1]}
        ) from exc


def _expected_latest(alias: dict | None) -> Any:
    """The alias condition a versioned write commits under (see ``MetadataWrite``)."""
    if not alias:
        return None
    if alias.get("latest") is None:
        return NO_LATEST
    return int(alias["latest"])


def _latest_version(
    repo, tenant_id: str, entity_id: str, alias: dict | None, namespace: str
) -> int:
    """The namespace's highest stored version, the base the next version goes above.

    The alias's ``latest`` is authoritative when present. An alias without one (a
    value written without a version, for example the flat-key mirror before it
    versioned, over a namespace that already had ``VERSION#1``) does not mean the
    namespace has no versions, so the stored rows are read instead of re-planning
    ``VERSION#1`` into a collision.
    """
    if not alias:
        return 0
    if alias.get("latest") is not None:
        return int(alias["latest"])
    rows = repo.list_meta_versions(tenant_id, entity_id, namespace)
    return max((int(r.get("meta_version", r.get("version", 0)) or 0) for r in rows), default=0)


# ---------------------------------------------------------------------------
# Diff read
# ---------------------------------------------------------------------------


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


#: Public name for the field-diff used by core version diffs too.
diff_values = _diff_values


def diff_namespace_versions(
    repo, *, tenant_id: str, entity_id: str, namespace: str, from_version: int, to_version: int
) -> dict:
    """Assemble the contracts/metadata-diff document for two versions.

    Returns ``{namespace, fromVersion, toVersion, changes: [...]}`` where each
    change carries field VALUES — so the route gates this read behind the
    ``write``/``promote``/``rollback`` grant. Entity-whole only.

    Raises:
        ValueError: entity absent, or either version not found ("not found" in
            the message — the route maps it to 404).
    """
    entity = repo.get(tenant_id, entity_id)
    if entity is None:
        raise ValueError(f"Entity {entity_id} not found")

    from_record = repo.get_meta_version(tenant_id, entity_id, namespace, from_version)
    if from_record is None:
        raise ValueError(
            f"Metadata version {namespace}#{from_version} not found on entity {entity_id}"
        )
    to_record = repo.get_meta_version(tenant_id, entity_id, namespace, to_version)
    if to_record is None:
        raise ValueError(
            f"Metadata version {namespace}#{to_version} not found on entity {entity_id}"
        )

    return {
        "namespace": namespace,
        "fromVersion": from_version,
        "toVersion": to_version,
        "changes": _diff_values(from_record.get("value"), to_record.get("value")),
    }


# ---------------------------------------------------------------------------
# System write envelope (E1 engine + trust boundary)
# ---------------------------------------------------------------------------


def _minted_flat_key_writes(
    repo,
    *,
    tenant_id: str,
    entity_id: str,
    entity: dict,
    namespace: str,
    value: Any,
    now: str,
    by: str,
    provenance: dict[str, Any],
) -> list[MetadataWrite]:
    """Writes that keep the flat metadata a pipeline minted the entity with in step
    with its own type's namespace.

    ``POST /entities`` stores mint-time metadata as one namespace per flat key, and
    every later system write lands in ``entity.{entityTypeId}``, so the two copies
    diverge: an ``on_open`` live interview kept its first window's flat ``description``
    and ``analysisStatus: live`` while ``entity.interview`` read final (found on
    a test deployment), and the list badge reads the flat ``analysisStatus``. Only the entity's
    own type namespace refreshes, and only flat keys that already hold a plain
    (non-dict) production value, so no other namespace's field of the same name can
    overwrite it and nothing new appears flat. The flat copy is a mirror written in the
    same transaction as the namespace. A flat key that has versions (every minted key:
    ``POST /entities`` stores ``VERSION#1`` with ``latest: 1``) gets the next version
    as production, so its ``production``/``latest`` pointers stay true and a later
    user edit of the key appends above it; only a key that never had a version is
    written as a plain value.
    """
    type_id = str(entity.get("entity_type_id") or entity.get("entityTypeId") or "")
    if not type_id or namespace != f"entity.{type_id}" or not isinstance(value, dict):
        return []
    writes: list[MetadataWrite] = []
    for alias in repo.list_meta_aliases(tenant_id, entity_id):
        key = str(alias.get("namespace") or "")
        if key not in value or key == namespace or "production_value" not in alias:
            continue
        if isinstance(alias["production_value"], dict) or alias["production_value"] == value[key]:
            continue
        latest = _latest_version(repo, tenant_id, entity_id, alias, key)
        if latest == 0 and alias.get("versioned") is False:
            writes.append(
                _simple_write(
                    namespace=key,
                    new_value=value[key],
                    alias=alias,
                    force_candidate=False,
                    now=now,
                    by=by,
                )
            )
            continue
        _version, _outcome, write = _plan_namespace_version(
            namespace=key,
            new_value=value[key],
            alias=alias,
            now=now,
            created_by=by,
            gate_cfg={"write_mode": "direct"},
            compliance_for_gate=str(entity.get("compliance_status") or "unvalidated"),
            latest=latest,
            **provenance,
        )
        writes.append(write)
    return writes


def record_system_namespace_write(
    repo,
    *,
    tenant_id: str,
    entity_id: str,
    namespace: str,
    value: dict,
    principal: str,
    ctx: ActivityContext,
    run_id: str | None = None,
    confidence: float | None = None,
    force_candidate: bool = False,
    write_mode_override: str | None = None,
    write_mode_resolver: WriteModeResolver,
    validator: MetadataValidator,
    execution_id: str | None = None,
    provenance: dict | None = None,
    events_for: EventsFor | None = None,
) -> dict:
    """Versioned write for system/pipeline writers against an entity namespace.

    Append an immutable MetaVersion, apply the shared gate and move the alias, in
    one transaction with its Activity row. ``force_candidate`` is the
    trust-boundary override — an unverified / test / draft producing run never
    advances production. ``write_mode_override`` applies caller-precedence
    for sanctioned system writers.

    ``versioningEnabled=false`` degrades to a simple value write; a
    forced-candidate write against such a namespace is rejected.

    Returns ``{"namespace", "version", "state", "compliance_status",
    "effective_write_mode", "gate_reason", "versioned"}``.

    The value is checked against the namespace's block (newest live major, from the resolved
    config) before anything is written.

    Raises:
        ValueError: entity not found ("not found" — the route maps it to 404).
        MetadataValidationFailed: the value breaks the block (422); nothing is written.
        NonVersionedDryRunRejected: forced-candidate write on a non-versioned
            namespace (the route maps it to 422).
    """
    resolver = write_mode_resolver
    for attempt in range(1, _VERSION_ALLOCATION_ATTEMPTS + 1):
        entity = repo.get(tenant_id, entity_id, with_metadata=False)
        if entity is None:
            raise ValueError(f"Entity {entity_id} not found")
        gate_cfg = _resolve_gate_cfg(resolver, namespace)
        # A system write REPLACES the value, so the value checked is the value given, whole.
        _status, errors, artifacts = validator.validate(
            _bindings_of({namespace: gate_cfg}), {namespace: value}
        )
        if errors:
            raise MetadataValidationFailed(errors)
        if write_mode_override in ("direct", "gated", "review"):
            gate_cfg = {**gate_cfg, "write_mode": write_mode_override}
        now = utc_iso()
        compliance_status = entity.get("compliance_status", "unvalidated")
        alias = repo.get_meta_alias(tenant_id, entity_id, namespace)

        if _versioning_disabled(gate_cfg):
            write = _simple_write(
                namespace=namespace,
                new_value=value,
                alias=alias,
                force_candidate=force_candidate,
                now=now,
                by=principal,
            )
            version, outcome = None, OUTCOME_PRODUCTION
        else:
            version, outcome, write = _plan_namespace_version(
                namespace=namespace,
                new_value=value,
                alias=alias,
                now=now,
                created_by=principal,
                gate_cfg=gate_cfg,
                compliance_for_gate=compliance_status,
                run_id=run_id,
                confidence=confidence,
                force_candidate=force_candidate,
                execution_id=execution_id,
                provenance=provenance,
                latest=_latest_version(repo, tenant_id, entity_id, alias, namespace),
                block_version=_block_versions(artifacts).get(namespace),
            )
        if version is None:
            gate_reason = "non_versioned_simple_write"
        elif force_candidate:
            gate_reason = "forced_candidate:unverified_or_test_run"
        elif outcome == OUTCOME_PRODUCTION:
            gate_reason = "gate_pass"
        else:
            gate_reason = "gate_hold"
        _attach_events(
            write,
            events_for,
            {
                "namespace": namespace,
                "version": version,
                "state": outcome,
                "versioned": version is not None,
                "compliance_status": compliance_status,
                "gate_reason": gate_reason,
            },
        )
        flat = (
            _minted_flat_key_writes(
                repo,
                tenant_id=tenant_id,
                entity_id=entity_id,
                entity=entity,
                namespace=namespace,
                value=value,
                now=now,
                by=principal,
                provenance={
                    "run_id": run_id,
                    "execution_id": execution_id,
                    "provenance": provenance,
                },
            )
            if outcome == OUTCOME_PRODUCTION
            else []
        )
        try:
            repo.write_metadata(tenant_id, entity_id, [write, *flat], ctx=ctx)
            break
        except ConditionFailed as exc:
            _raise_exhausted(exc, entity_id, attempt)

    return {
        "namespace": namespace,
        "version": version,
        "state": outcome,
        "compliance_status": compliance_status,
        "effective_write_mode": gate_cfg.get("write_mode"),
        "gate_reason": gate_reason,
        "versioned": version is not None,
    }


# ---------------------------------------------------------------------------
# User patch (schema-scoped) — the four-step enforcement order
# ---------------------------------------------------------------------------


def apply_metadata_patch(
    repo,
    *,
    tenant_id: str,
    entity_id: str,
    patch: dict,
    user_id: str,
    validator: MetadataValidator,
    write_mode_resolver: WriteModeResolver,
    grants: list[Any] | None = None,
    resource_tenant_id: str | None = None,
    grant_tenant_id: str | None = None,
    scope: str = "entity",
    clear_fields: dict[str, set[str]] | None = None,
    pipeline_authority: bool = False,
    ctx: ActivityContext,
    events_for: EventsFor | None = None,
    extend: Callable[[Any], None] | None = None,
) -> MetadataResult:
    """Validate + persist a schema-scoped metadata patch (versioned, gate-aware).

    Enforcement order, server-side: **grants → namespace rule → validate →
    editability → gate**.

    * **namespace rule**: every namespace's block config resolves (422 / 503).
    * **validate**: the patch is merged into the stored value and THAT value is checked
      against the block's newest live major; a NON_COMPLIANT result returns 422 with
      field-level errors, nothing persists. A failure on a key the patch did not send is not
      reported.
    * **editability**: any patched field the artifact just checked marks
      ``editable=false`` is a field-level 422 — floors are unoverridable, dry-run included.
    * **grants**: the principal must hold the ``write`` grant for
      each patched namespace (shared matcher, tenant-bound, ``scope="entity"``);
      otherwise :class:`MetadataGrantDenied` (the route maps it to 403). No grant
      list supplied (legacy/tests) skips the grant step.

      ``pipeline_authority=True`` skips it DELIBERATELY, and is the only
      sanctioned way to do so on a live path: an unattended node write is backed
      by a verified producing run, whose pipeline's declared write targets were
      already grant-checked against the SAVING principal — the same
      authority model :func:`record_system_namespace_write` runs on. It is a named
      argument rather than ``grants=None`` so the intent is legible at the call
      site and cannot be reached by accidentally passing nothing; the caller must
      have established the provenance FIRST.
    * **gate**: the shared write-mode gate routes each namespace to production or
      candidate; ``versioningEnabled=false`` degrades to a simple mirror write
      (no MetaVersion/alias).

    Per namespace: the patched value is appended as a new immutable ``MetaVersion``
    above the namespace's highest stored version (an alias that lost its ``latest``
    pointer does not restart numbering at ``VERSION#1``) and routed through the
    shared gate. Production outcomes repoint the
    ``production`` alias and update the entity-row mirror; candidate outcomes park
    the version and leave production + the mirror untouched.

    The entity row's ``metadata`` mirror is updated only when at least one
    namespace advanced to production.

    ``clear_fields`` (per namespace, fields
    to REMOVE from the merged value. It exists because the compiled schema
    rejects JSON ``null`` for every declared property (``{"type": "string"}``
    does not admit ``None``), so "clear this field" cannot travel as a null in
    ``patch`` — it would 422 at step 1. A cleared field is still a WRITE: it is
    held to the editability floor exactly like a set one. ``patch[namespace]``
    may be ``{}`` when a namespace only clears. Default ``None`` keeps every
    existing caller's merge-only semantics.

    ``extend`` is called with the transaction's ``EntityWrite`` just before it
    commits (once per attempt) so the caller's own rows land in the SAME transaction
    as the metadata. It is never called when validation, editability or grants
    reject the patch, so a rejected write leaves none of the caller's rows behind.

    Raises:
        ValueError: entity not found.
        MetadataGrantDenied: the principal lacks a ``write`` grant (403).
    """
    resolver = write_mode_resolver
    clears: dict[str, set[str]] = {ns: set(fs) for ns, fs in (clear_fields or {}).items()}
    entity = repo.get(tenant_id, entity_id)
    if entity is None:
        raise ValueError(f"Entity {entity_id} not found")

    # 1. GRANTS — the principal must hold the write grant for every namespace
    #    (scope="entity"). Raises MetadataGrantDenied → 403 (nothing persists). A None grants
    #    list (legacy/tests) skips this step. First, so a caller without the grant learns
    #    nothing about a namespace.
    #
    #    ``pipeline_authority`` skips it for an unattended node write whose
    #    producing run the CALLER already verified: that pipeline's declared write
    #    targets were grant-checked against the saving principal at save time, so
    #    re-checking the node's own service principal here would demand a second,
    #    broader grant and turn every pipeline into a grant holder. Explicit
    #    argument, not an inferred one — see the docstring.
    if grants is not None and not pipeline_authority:
        for namespace in patch:
            assert_write_grant(
                grants,
                namespace,
                grant_tenant_id=grant_tenant_id or tenant_id,
                resource_tenant_id=resource_tenant_id or tenant_id,
                scope=scope,
                action="write",
            )

    # 2. NAMESPACE RULE — every namespace must have a block with a usable major before the
    #    first write: 422 no block, 422 no usable major, 503 schema service unavailable.
    gate_cfgs = {ns: _resolve_gate_cfg(resolver, ns) for ns in patch}

    # 3. VALIDATE — the value that will be stored (the patch merged into the stored value, the
    #    cleared fields removed), against the block of the resolved major. 422, nothing
    #    persists. A failure on a key the patch did not send is not this write's.
    stored = entity.get("metadata") or {}
    merged: dict[str, Any] = {}
    for ns, fields in patch.items():
        if isinstance(fields, dict):
            value = {**(stored.get(ns) or {}), **fields}
            for cleared in clears.get(ns, ()):
                value.pop(cleared, None)
            merged[ns] = value
        else:
            merged[ns] = fields
    sent_keys = {
        ns: frozenset(fields) | frozenset(clears.get(ns, ()))
        for ns, fields in patch.items()
        if isinstance(fields, dict) and isinstance(stored.get(ns), dict)
    }
    status, errors, artifacts = validator.validate(
        _bindings_of(gate_cfgs), merged, sent_keys=sent_keys
    )
    if status == ComplianceStatus.NON_COMPLIANT:
        return MetadataResult(
            compliance_status=status, validation_errors=errors, updated_entity=None
        )
    block_versions = _block_versions(artifacts)

    # 3a. EDITABILITY — field-level editable=false rejection, read off the artifact just
    #     checked. Floors are unoverridable; a locked field is a 422 exactly like
    #     validation. A CLEARED field is a write too, so it is held to the same floor.
    editability_view = {
        ns: {**(fields if isinstance(fields, dict) else {}), **dict.fromkeys(clears.get(ns, ()))}
        for ns, fields in patch.items()
    }
    edit_errors = editability_errors(
        {ns: capabilities_by_name(a.capabilities()) for ns, a in artifacts.items()},
        editability_view,
    )
    if edit_errors:
        return MetadataResult(
            compliance_status=ComplianceStatus.NON_COMPLIANT,
            validation_errors=edit_errors,
            updated_entity=None,
        )

    for attempt in range(1, _VERSION_ALLOCATION_ATTEMPTS + 1):
        if attempt > 1:
            entity = repo.get(tenant_id, entity_id)
            if entity is None:
                raise ValueError(f"Entity {entity_id} not found")
        now = utc_iso()
        metadata = dict(entity.get("metadata") or {})
        aliases = {str(a.get("namespace")): a for a in repo.list_meta_aliases(tenant_id, entity_id)}
        writes: list[MetadataWrite] = []
        created_versions: dict[str, int] = {}
        results: list[dict] = []
        production_namespaces: list[str] = []
        non_versioned_namespaces: list[str] = []

        for namespace, fields in patch.items():
            gate_cfg = gate_cfgs[namespace]
            base = metadata.get(namespace)
            new_value = {**(base or {}), **fields} if isinstance(fields, dict) else fields
            # Explicit removals ride the same version as the sets, so a location's
            # "address changed, placeId cleared" is ONE fact, not two.
            if isinstance(new_value, dict):
                for cleared in clears.get(namespace, ()):
                    new_value.pop(cleared, None)

            # 4. GATE — versioningEnabled=false degrades to a simple value
            #    write INSIDE the gate path (callers never branch around it).
            if _versioning_disabled(gate_cfg):
                simple = _simple_write(
                    namespace=namespace,
                    new_value=new_value,
                    alias=aliases.get(namespace),
                    force_candidate=False,
                    now=now,
                    by=user_id,
                )
                _attach_events(
                    simple,
                    events_for,
                    {
                        "namespace": namespace,
                        "version": None,
                        "state": OUTCOME_PRODUCTION,
                        "versioned": False,
                        "compliance_status": status.value,
                    },
                )
                writes.append(simple)
                metadata[namespace] = new_value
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

            version, outcome, write = _plan_namespace_version(
                namespace=namespace,
                new_value=new_value,
                alias=aliases.get(namespace),
                now=now,
                created_by=user_id,
                gate_cfg=gate_cfg,
                compliance_for_gate=status.value,
                latest=_latest_version(
                    repo, tenant_id, entity_id, aliases.get(namespace), namespace
                ),
                block_version=block_versions.get(namespace),
            )
            _attach_events(
                write,
                events_for,
                {
                    "namespace": namespace,
                    "version": version,
                    "state": outcome,
                    "versioned": True,
                    "compliance_status": status.value,
                },
            )
            writes.append(write)
            if outcome == OUTCOME_PRODUCTION:
                metadata[namespace] = new_value
                production_namespaces.append(namespace)
            created_versions[namespace] = version
            results.append(
                {
                    "namespace": namespace,
                    "version": version,
                    "state": outcome,
                    "write_mode": gate_cfg.get("write_mode"),
                    "versioned": True,
                }
            )

        # The entity's compliance status follows a production write; CORE changes
        # (and gets a new version) only when it actually changed.
        core_updates = None
        if production_namespaces and (
            entity.get("compliance_status") != status.value
            or (entity.get("validation_errors") or []) != (errors or [])
        ):
            core_updates = {"compliance_status": status.value, "validation_errors": errors}
        try:
            extra = {"extend": extend} if extend is not None else {}
            repo.write_metadata(
                tenant_id,
                entity_id,
                writes,
                ctx=ctx,
                core_before=entity,
                core_updates=core_updates,
                **extra,
            )
            break
        except ConditionFailed as exc:
            _raise_exhausted(exc, entity_id, attempt)

    updated = {**entity, "metadata": metadata}
    if core_updates:
        updated.update(core_updates)
    return MetadataResult(
        compliance_status=status,
        validation_errors=errors,
        updated_entity=updated,
        updated_namespaces=production_namespaces,
        created_versions=created_versions,
        results=results,
        non_versioned_namespaces=non_versioned_namespaces,
    )


# ---------------------------------------------------------------------------
# Promote / rollback (repoint the production alias)
# ---------------------------------------------------------------------------


def repoint_production(
    repo,
    *,
    tenant_id: str,
    entity_id: str,
    namespace: str,
    n: int,
    user_id: str,
    action: str,
    ctx: ActivityContext,
    require_distinct_promoter: bool = False,
    events_for: EventsFor | None = None,
) -> dict:
    """Promote or roll back: repoint the ``production`` alias to version ``n``.

    Pointer move only — no new version record, ``latest`` untouched (the next
    write still appends above the full history). Promote additionally clears the
    ``candidate`` slot when it was exactly the promoted version. The alias row's
    production value follows the pointer in the same transaction, with Activity;
    ``compliance_status`` is NOT recomputed — the promoted value was validated when
    written. ``requireDistinctPromoter`` (opt-in four-eyes) blocks a promote by the
    candidate's own author.

    Returns:
        ``{"from_version": int | None, "to_version": n, "value": <ns value>}``.

    Raises:
        ValueError: entity, namespace, or version ``n`` not found ("not found"
            in the message — routes map it to 404).
        DistinctPromoterRequired: four-eyes violation (the route maps it to 403).
    """
    entity = repo.get(tenant_id, entity_id, with_metadata=False)
    if entity is None:
        raise ValueError(f"Entity {entity_id} not found")

    version = repo.get_meta_version(tenant_id, entity_id, namespace, n)
    if version is None:
        raise ValueError(f"Metadata version {namespace}#{n} not found on entity {entity_id}")

    # Four-eyes: under the opt-in flag, the promoter must differ from the
    # candidate version's author. Self-promotion is otherwise first-class.
    if require_distinct_promoter and action == "promote":
        author = version.get("created_by")
        if author is not None and author == user_id:
            raise DistinctPromoterRequired(namespace, n, str(author))

    for attempt in range(1, _VERSION_ALLOCATION_ATTEMPTS + 1):
        alias = repo.get_meta_alias(tenant_id, entity_id, namespace) or {}
        prior = alias.get("production")
        from_version = int(prior) if prior is not None else None
        new_alias = {
            **alias,
            "namespace": namespace,
            "production": n,
            "production_value": version.get("value"),
            "updated_at": utc_iso(),
            "updated_by": user_id,
        }
        candidate = alias.get("candidate")
        if action == "promote" and candidate is not None and int(candidate) == n:
            new_alias.pop("candidate", None)  # consumed by this promote
        if alias and alias.get("latest") is None:
            # An alias whose pointers were dropped regains them: the repointed
            # version is versioned again and the next write appends above history.
            new_alias.pop("versioned", None)
            new_alias["latest"] = max(
                n, _latest_version(repo, tenant_id, entity_id, alias, namespace)
            )
        write = MetadataWrite(
            namespace=namespace,
            alias=new_alias,
            expected_latest=_expected_latest(alias),
            kind="metadata.promoted" if action == "promote" else "metadata.rolled_back",
            from_version=from_version,
            to_version=n,
        )
        _attach_events(
            write,
            events_for,
            {
                "namespace": namespace,
                "version": n,
                "state": OUTCOME_PRODUCTION,
                "versioned": True,
                "from_version": from_version,
                "to_version": n,
            },
        )
        try:
            repo.write_metadata(tenant_id, entity_id, [write], ctx=ctx)
            break
        except ConditionFailed as exc:
            _raise_exhausted(exc, entity_id, attempt)

    return {"from_version": from_version, "to_version": n, "value": version.get("value")}
