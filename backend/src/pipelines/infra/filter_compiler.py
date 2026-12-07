"""Grant-compiled per-action visibility filters.

Compiles the caller's CURRENT pipeline grants into an OpenSearch bool clause
for a given action, so list surfaces show exactly the pipelines the single
decision point (:mod:`infra.authorization`) would allow:

* ``view`` — the pipeline list;
* ``trigger`` — bin eligibility (which pipelines can this user drop assets
  onto / manually run);
* any other of the 8 actions — the same compilation applies.

Correctness invariant (CI property test): **filter-visible ⊆
authorize-visible** per action. Both sides read the same grants through the
same action-coverage rule (``shared_utilities.pipeline_grants``), so the
compiled query can never widen past a per-pipeline ``authorize`` decision.

No stale materialization: filters are compiled from grants loaded live at
request time (``load_pipeline_grants``); nothing is cached or denormalized.

A caller with ZERO grants for the action compiles to :data:`MATCH_NOTHING` —
the list is honestly empty (an empty-state, never an error, never a bypass).
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

# Module reference (not a bare-name import) so tests patching
# ``infra.authorization.load_pipeline_grants`` affect this compiler too —
# one patch point for the one grant loader.
from infra import authorization as _authorization

from shared_utilities.pipeline_grants import (
    GrantTargets,
    PipelineGrant,
    compile_grant_targets,
)

logger = Logger(child=True)

#: A bool clause that matches no documents — the honest zero-grant result.
MATCH_NOTHING: dict[str, Any] = {"match_none": {}}

#: A bool clause that matches all documents — used when a grant carries the
#: tenant-wide ``"*"`` target (tenant isolation is still enforced by the
#: mandatory tenant_id term the search client always applies).
MATCH_ALL: dict[str, Any] = {"match_all": {}}


def compile_targets_filter(targets: GrantTargets) -> dict[str, Any]:
    """Compile pre-computed grant targets into an OpenSearch bool clause.

    The clause matches a pipeline iff its id is individually granted OR it
    carries any granted tag — the exact disjunction ``GrantTargets.matches``
    evaluates, keeping filter and decision point provably aligned.
    """
    if targets.all_pipelines:
        return MATCH_ALL
    if targets.is_empty:
        return MATCH_NOTHING

    should: list[dict[str, Any]] = []
    if targets.pipeline_ids:
        should.append({"terms": {"pipeline_id": sorted(targets.pipeline_ids)}})
    if targets.tags:
        should.append({"terms": {"tags": sorted(targets.tags)}})
    return {"bool": {"should": should, "minimum_should_match": 1}}


def compile_action_filter(grants: list[PipelineGrant], action: str) -> dict[str, Any]:
    """Compile a grant set into the visibility filter for *action*."""
    return compile_targets_filter(compile_grant_targets(grants, action))


def compile_team_scope_filter(teams: list[str]) -> dict[str, Any]:
    """Compile the team-scope visibility boundary.

    A pipeline is visible only when it is tenant-scoped (no ``team_id``)
    OR its ``team_id`` is one of the caller's teams. Mirrors the boundary
    the single decision point enforces (``infra.authorization``): a
    non-member never sees a team-scoped pipeline in any list, even with a
    matching tag grant — visibility mirrors reach.
    """
    should: list[dict[str, Any]] = [
        # Tenant-scoped: no team_id on the document (or explicit null).
        {"bool": {"must_not": [{"exists": {"field": "team_id"}}]}},
    ]
    if teams:
        should.append({"terms": {"team_id": sorted(set(teams))}})
    return {"bool": {"should": should, "minimum_should_match": 1}}


def visibility_filter_for_current_user(
    tenant_id: str,
    user_id: str,
    teams: list[str],
    action: str = "view",
    role: str | None = None,
) -> dict[str, Any]:
    """Load the caller's live grants and compile the *action* filter.

    The returned clause is passed to ``PipelineSearchClient.search_pipelines``
    as ``visibility_filter`` where it composes (must) with the mandatory
    tenant filter. Zero grants → :data:`MATCH_NOTHING` → honest empty list.

    The team-scope boundary composes as a conjunct: grant match
    AND (tenant-scoped OR owning team ∈ caller's teams). Scope narrows
    visibility, never widens it.
    """
    grants = _authorization.load_pipeline_grants(tenant_id, user_id, teams, role)
    compiled = compile_action_filter(grants, action)
    if compiled is MATCH_NOTHING:
        logger.debug(
            "Zero pipeline grants for action — compiling match_none",
            extra={"tenant_id": tenant_id, "user_id": user_id, "action": action},
        )
        return compiled
    return {
        "bool": {
            "must": [compiled, compile_team_scope_filter(teams)],
        }
    }
