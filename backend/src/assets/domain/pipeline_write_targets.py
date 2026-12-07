"""System-envelope confused-deputy guard — pure Python.

The user-patch form checks the *caller's* grants; the system-envelope form
checks the *pipeline's declared write targets*. Those two checks together close
the confused-deputy hole: a grant-poor user cannot launder a metadata write
through a pipeline they can merely *trigger*, because the namespaces a
node/pipeline may write are fixed in its definition and validated **at pipeline
save time** against the *saving* principal's ``write`` grants.

This module owns the contract + two pure helpers so both the pipelines save path
(save-time validation) and the Asset system-envelope handler (execution-time
enforcement) share one implementation — the pipelines domain lives in a separate
Lambda layer and cannot import the Asset domain, so the save path calls
:func:`validate_declared_write_targets` (documented seam) while the Asset write
path calls :func:`assert_envelope_target_declared`.

Enforcement points:

* **Save time** (:func:`validate_declared_write_targets`) — every namespace a
  pipeline declares it will write must be covered by the *saving* principal's
  ``write`` grant. Called by the pipelines save path (or a test standing in for
  it) before the pipeline definition is persisted; a declared target the saver
  cannot write is a save-time rejection.
* **Execution time** (:func:`assert_envelope_target_declared`) — a system
  envelope must target a namespace the pipeline actually declared; an envelope
  targeting an undeclared namespace is rejected (the run gets an error, nothing
  is recorded).
"""

from __future__ import annotations

from typing import Any

from shared_utilities.metadata_grants import grants_allow


class UndeclaredWriteTargetError(Exception):
    """A system envelope targets a namespace the pipeline never declared.

    Execution-time rejection: the write is refused and nothing is recorded. The
    route maps this to a 403 (the envelope is attempting a write outside the
    pipeline's sanctioned surface).
    """

    def __init__(self, namespace: str, declared: list[str]) -> None:
        self.namespace = namespace
        self.declared = list(declared)
        super().__init__(
            f"System envelope targets undeclared namespace '{namespace}'; the "
            f"pipeline declared write targets {sorted(self.declared)!r}."
        )


class UngrantedWriteTargetError(Exception):
    """A pipeline declares a write target its SAVING principal cannot write.

    Save-time rejection raised by :func:`validate_declared_write_targets`. The
    pipelines save path maps this to a 403 — a grant-poor author may not declare
    a write to a namespace they lack the ``write`` grant for.
    """

    def __init__(self, namespace: str, scope: str) -> None:
        self.namespace = namespace
        self.scope = scope
        super().__init__(
            f"Cannot save a pipeline declaring a metadata write to namespace "
            f"'{namespace}' (scope={scope}): the saving principal lacks the "
            f"'write' grant for it."
        )


def validate_declared_write_targets(
    declared_namespaces: list[str],
    grants: list[Any],
    *,
    grant_tenant_id: str,
    resource_tenant_id: str,
    scope: str = "asset",
) -> None:
    """Save-time: assert the saving principal can write every declared target.

    Each declared namespace must be covered by a ``write`` grant of the *saving*
    principal (shared matcher, deny-by-default, tenant-bound). The first target
    the principal cannot write raises :class:`UngrantedWriteTargetError`.

    Called by the pipelines save path. Implemented here — in the
    Asset domain — because the pipelines domain is a separate Lambda layer; the
    save path imports this helper (documented seam).
    """
    for namespace in declared_namespaces or []:
        if not grants_allow(
            grants,
            "write",
            namespace,
            scope,
            grant_tenant_id=grant_tenant_id,
            resource_tenant_id=resource_tenant_id,
        ):
            raise UngrantedWriteTargetError(namespace, scope)


def assert_envelope_target_declared(
    namespace: str,
    declared_namespaces: list[str] | None,
) -> None:
    """Execution-time: assert the envelope targets a declared namespace.

    ``declared_namespaces`` is the pipeline's declared metadata write-target set,
    carried on the system envelope. ``None`` means "no declared-target contract
    supplied" — e.g. a legacy/manual system write or a non-pipeline caller — and
    is NOT enforced here (the run-provenance trust boundary + the scope owner's
    manual-write grant gate still govern it). An empty list means the pipeline
    declared NO metadata targets, so any target is undeclared. A namespace absent
    from a non-empty declared set is rejected.

    Interim contract: the declared-target set is
    still taken from the request body, so this guard only NARROWS a write; it
    never grants one. A forged ``declaredWriteTargets`` therefore gains nothing:
    the caller's namespace grant is required unless the call has pipeline
    authority (a service principal with a verified run,
    ``metadata_enforcement.has_pipeline_authority``). The named fast-follow is to
    resolve the declared targets SERVER-SIDE from the persisted pipeline/node
    definition (keyed by ``createdByRunId``) so that a pipeline also cannot write
    outside the targets it declared at save time.
    """
    if declared_namespaces is None:
        return
    if namespace not in declared_namespaces:
        raise UndeclaredWriteTargetError(namespace, declared_namespaces)
