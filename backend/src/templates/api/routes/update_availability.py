"""Bulk version update-availability route — the ONE answer to "is this still current?".

    POST /templates/update-availability    body: {refs: [{destination, runtimeResourceId}]}

One call annotates one page: the client sends the runtime references it
is rendering — never entry ids it has denormalised — and gets, per reference,
whether the source template has a newer version *this tenant may see*. Templates
answers alone: lineage, targeting and availability all live here, so a
consumer that cached an ``update_available`` flag in its own store would have to
re-implement all three to keep it true, and would drift the first time an admin
retargets an entry.

Visibility is evaluated with the **browse verb** of the availability
specification. That single choice carries three ACs:

* *hidden* entries — importable by direct reference, absent from browse — never
  produce a newer-version answer;
* a tenant excluded by targeting after importing learns nothing further, not
  even that newer versions exist;
* an entry that no longer resolves at all answers ``source_unavailable``,
  plainly, rather than erroring the whole page.

That last answer carries a ``sourceState`` naming *why*, to the one degree the
importing tenant is entitled to: ``deprecated`` (a lifecycle fact about content
they already hold) or ``unavailable`` (everything else, undifferentiated,
because every other reason is the visibility decision browse refused). See
:class:`domain.update_availability.SourceState` — a consumer needs the distinction to say
"this source was retired, stop building on it" instead of the same shrug it
gives a targeting exclusion.

"""

from __future__ import annotations

from typing import Any

import deps
import rbac
from aws_lambda_powertools import Logger
from domain.availability import entry_state_from_root, evaluate
from domain.update_availability import (
    SourceState,
    UpdateAvailabilityState,
    compare_update_availability,
    newest_eligible_version,
    source_state_for_root,
)
from handler import app, tracer
from infra.environment import request_env

from models import UpdateAvailabilityRef, UpdateAvailabilityRequest
from shared_utilities import json_response, parse_request_body
from shared_utilities.update_availability import RemedyKind

logger = Logger(child=True)


@app.post("/templates/update-availability")
@tracer.capture_method
def update_availability():
    """Answer version update-availability for up to a page of runtime references."""
    ctx = rbac.require_permission("templates:read")
    body = parse_request_body(app, UpdateAvailabilityRequest)

    repo = deps.repo()
    imports_repo = deps.imports_repo()

    # Deduplicate but answer every submitted ref: the response is keyed by the
    # reference, so the client zips rows without positional bookkeeping.
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for ref in body.refs:
        key = (ref.destination, ref.runtime_resource_id)
        if key in seen:
            continue
        seen[key] = _with_shared_shape(_answer(repo, imports_repo, ctx.tenant_id, ref))

    return json_response({"items": list(seen.values())})


def _with_shared_shape(row: dict[str, Any]) -> dict[str, Any]:
    """Add the cross-resource :class:`UpdateAvailability` field names to a row.

    Templates predates the standardisation and its wire is
    ``status``/``imported_version``/``newest_visible_version``/``source_job_id``,
    while nodes, prompts, schemas and agents all answer
    ``state``/``current_version``/``latest_version``/``remedy``. A consumer of "the
    shared contract" therefore could not treat the five uniformly, which is the one
    claim the standardisation makes.

    Fixed **additively**: the legacy names stay (``entities``'s templates gateway
    restates them deliberately to avoid coupling, and existing clients read them),
    and the shared names are added alongside. New consumers can use one shape for
    every domain; nothing that reads the old names breaks.

    The invariants hold on the added fields too: only ``update_available`` carries
    ``latest_version`` and a ``remedy``, and ``no_lineage``/``source_unavailable``
    carry no version facts.
    """
    status = row.get("status")
    row["state"] = status

    imported = row.get("imported_version")
    if imported:
        row["current_version"] = imported

    if status == UpdateAvailabilityState.UPDATE_AVAILABLE.value:
        newest = row.get("newest_visible_version")
        if newest:
            row["latest_version"] = newest
        remedy: dict[str, Any] = {"kind": RemedyKind.TEMPLATE_UPDATE.value}
        # The route to the remedy — the update hangs off the job that created the
        # resource, exactly as the legacy `source_job_id` says.
        job_id = row.get("source_job_id")
        if job_id:
            remedy["source_job_id"] = job_id
        row["remedy"] = remedy

    return row


def _answer(
    repo: Any, imports_repo: Any, tenant_id: str, ref: UpdateAvailabilityRef
) -> dict[str, Any]:
    """One reference's update-availability row. Every outcome is a row, never a raise."""
    row: dict[str, Any] = {
        "destination": ref.destination,
        "runtime_resource_id": ref.runtime_resource_id,
    }

    lineage = imports_repo.get_lineage(
        tenant_id, destination=ref.destination, runtime_resource_id=ref.runtime_resource_id
    )
    if lineage is None:
        # Not created by an import (or provenance never recorded): the em-dash
        # case, and deliberately indistinguishable between the two — an update-availability
        # endpoint has no better knowledge to offer.
        row["status"] = UpdateAvailabilityState.NO_LINEAGE.value
        return row

    # The tenant's own provenance is theirs to see regardless of what follows:
    # they imported this, and "where did it come from" is the lineage promise. What
    # the browse verb governs is knowledge about the entry's PRESENT — versions.
    row["entry"] = {"plane": lineage.plane, "entry_id": lineage.entry_id}
    row["imported_version"] = lineage.entry_version

    source_state, newest = _newest_visible(repo, tenant_id, lineage.plane, lineage.entry_id)
    if source_state is not None:
        row["status"] = UpdateAvailabilityState.SOURCE_UNAVAILABLE.value
        # No version facts on this row — not the newest, not a count, not the
        # imported-version comparison. "There is something newer" is exactly the
        # disclosure the browse evaluation refused.
        row.pop("imported_version")
        # WHY it stopped resolving, to the one degree that is this tenant's to
        # know: a deprecation is a lifecycle fact about content they already hold,
        # every other reason is the visibility decision browse refused. See
        # :class:`SourceState`.
        row["source_state"] = source_state
        return row

    row["status"] = compare_update_availability(lineage.entry_version, newest)
    if row["status"] == UpdateAvailabilityState.UPDATE_AVAILABLE.value:
        row["newest_visible_version"] = newest
        # **The route to the remedy.** The chip's whole job is to say "there is something
        # newer", and until this field existed the only click-through went to the
        # catalog — whose one button is a fresh *import*, which produces a second
        # independent resource and leaves this one stale forever. The update
        # hangs off the job that created the resource, so this is the id that leads to it.
        #
        # Only on `update_available`, for the same reason `newest_visible_version` is:
        # a route to an action is a disclosure that the action is worth taking.
        row["source_job_id"] = lineage.job_id
    return row


def _newest_visible(
    repo: Any, tenant_id: str, plane: str, entry_id: str
) -> tuple[str | None, str | None]:
    """Resolve one entry to ``(source_state, newest_eligible_version)``.

    ``source_state`` is ``None`` exactly when the entry resolves for this tenant,
    which is what separates the two ``None`` version answers that used to need a
    sentinel: ``(None, None)`` is a visible entry with nothing eligible — CURRENT,
    because there is nothing newer to see — while ``(state, None)`` is an entry
    that does not resolve at all.

    ``newest`` is the highest published, non-deprecated version visible under the
    **browse** verb.
    """
    if plane == "internal_template":
        resolved = repo.resolve_internal_template(entry_id, tenant_id=tenant_id)
        if resolved is None or resolved[1].is_deleted:
            # An internal template has no ``publication_state``: withdrawal is the
            # soft delete, and there is no deprecated-but-present root state to
            # name. Per-version deprecation exists as a field but is never set
            # (reserved for the R19 follow-on), so there is nothing to disclose.
            return SourceState.UNAVAILABLE.value, None
        owner_tenant_id, _template = resolved
        return None, newest_eligible_version(
            repo.list_template_versions(owner_tenant_id, entry_id), version_field="version"
        )

    if plane == "package":
        root = repo.get_package(entry_id)
        if root is None:
            return SourceState.UNAVAILABLE.value, None
        if not _browsable(root, tenant_id):
            return source_state_for_root(getattr(root, "publication_state", None)), None
        return None, newest_eligible_version(
            repo.list_package_releases(entry_id), version_field="package_release_version"
        )

    if plane == "resource":
        root = repo.get_standalone_root(entry_id)
        if root is None:
            return SourceState.UNAVAILABLE.value, None
        if not _browsable(root, tenant_id):
            return source_state_for_root(getattr(root, "publication_state", None)), None
        return None, newest_eligible_version(
            repo.list_standalone_releases(entry_id), version_field="resource_version"
        )

    logger.warning("Update-availability asked for an unknown plane", extra={"plane": plane})
    return SourceState.UNAVAILABLE.value, None


def _browsable(root: Any, tenant_id: str) -> bool:
    """The availability specification, browse verb — the whole point of this route.

    ``visible`` (rather than ``importable``) is correct here: an entry whose
    environment gates flag it (region, capabilities) is still *shown* in browse,
    and a user may reasonably be told a newer version exists even if importing it
    would be refused with the gate named. What must NOT leak is existence —
    hidden, disabled, unpublished, or targeting-excluded — and browse's exclusion
    gates are exactly that set.
    """
    decision = evaluate("browse", entry_state_from_root(root), request_env(tenant_id))
    return decision.visible
