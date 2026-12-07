"""Pipeline per-action grant vocabulary and matching — pure Python, no AWS.

Pipeline governance. A permission set may
carry **pipeline grants**: per-action rights over individual pipelines and/or
tag matches. This module is the single source of truth for:

* the 8-action vocabulary (:data:`PIPELINE_ACTIONS`);
* the grant shape (:class:`PipelineGrant`) and its author-time validation
  (:func:`validate_pipeline_grants`);
* the pure decision function (:func:`grants_allow`) that the pipelines
  domain's ``authorize(action, pipeline)`` client and the filter
  compiler both evaluate — one vocabulary, one matcher, no drift.

It lives in the core ``shared_utilities`` layer — NOT in a feature domain —
because per-domain Lambda layers package each domain's ``domain``/``infra`` as
bare top-level packages, so the pipelines Lambda cannot import the permissions
domain package (and vice versa). Both domains import THIS module instead.

Semantics (deny-by-default absolute):

* A grant confers its listed actions on the pipelines it targets — by id, by
  tag value, or via the ``"*"`` id wildcard (every pipeline in the tenant).
* ``view`` is NOT implicit: an action is allowed iff a grant names it (or
  carries the ``"*"`` action wildcard). No grant → no access, including view.
* Tags are tenant-scoped **values**, not entities: deleting a tag from a
  pipeline never touches permission sets referencing that value — the grant
  simply stops matching that pipeline.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Action vocabulary — exactly the 8 governed pipeline actions.
# ---------------------------------------------------------------------------

PIPELINE_ACTIONS: frozenset[str] = frozenset(
    {
        "view",
        "edit",
        "deploy",
        "test",
        "trigger",
        "promote",
        "abort_redrive",
        "delete",
    }
)

#: Action wildcard — a grant carrying this confers every pipeline action.
ACTION_WILDCARD = "*"

#: Target wildcard — a grant with this in ``pipeline_ids`` targets every
#: pipeline in the tenant. This is how the default (system) permission sets
#: provide initial visibility without any "no sets configured" special case.
TARGET_WILDCARD = "*"


class PipelineGrant(InternalModel):
    """One per-action grant over a set of pipelines.

    ``actions`` is a subset of :data:`PIPELINE_ACTIONS` (or ``["*"]``).
    Targets are ``pipeline_ids`` (individual ids, or the ``"*"`` wildcard)
    and/or ``tags`` (normalized lowercase tag values). A grant must name at
    least one action and at least one target.
    """

    actions: list[str] = Field(default_factory=list)
    pipeline_ids: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)


def validate_pipeline_grants(grants: list[PipelineGrant] | list[dict[str, Any]]) -> None:
    """Author-time validation of a permission set's pipeline grants.

    Raises:
        ValueError: When a grant names an unknown action, has no actions, or
            has no target (neither pipeline ids nor tags).
    """
    for i, raw in enumerate(grants):
        grant = raw if isinstance(raw, PipelineGrant) else PipelineGrant.model_validate(raw)
        if not grant.actions:
            raise ValueError(f"pipeline_grants[{i}]: at least one action is required")
        unknown = [a for a in grant.actions if a != ACTION_WILDCARD and a not in PIPELINE_ACTIONS]
        if unknown:
            raise ValueError(
                f"pipeline_grants[{i}]: unknown action(s) {unknown!r}. "
                f"Valid actions: {sorted(PIPELINE_ACTIONS)} or '*'."
            )
        if not grant.pipeline_ids and not grant.tags:
            raise ValueError(
                f"pipeline_grants[{i}]: a grant must target at least one "
                f"pipeline id (or '*') or tag value"
            )
        for tag in grant.tags:
            if not tag or tag != tag.strip().lower():
                raise ValueError(
                    f"pipeline_grants[{i}]: tag {tag!r} must be a non-empty, "
                    f"normalized-lowercase value"
                )


def _grant_covers_action(grant: PipelineGrant, action: str) -> bool:
    return ACTION_WILDCARD in grant.actions or action in grant.actions


def grant_matches(
    grant: PipelineGrant,
    action: str,
    pipeline_id: str,
    pipeline_tags: list[str] | set[str],
) -> bool:
    """Return True iff *grant* confers *action* on the given pipeline."""
    if not _grant_covers_action(grant, action):
        return False
    if TARGET_WILDCARD in grant.pipeline_ids or pipeline_id in grant.pipeline_ids:
        return True
    return bool(set(grant.tags) & set(pipeline_tags))


def grants_allow(
    grants: list[PipelineGrant],
    action: str,
    pipeline_id: str,
    pipeline_tags: list[str] | set[str],
) -> bool:
    """Single pure decision: do these grants allow *action* on this pipeline?

    Deny-by-default: no matching grant (including for ``view``) → ``False``.
    An unknown action is always denied (fail-closed).
    """
    if action not in PIPELINE_ACTIONS:
        return False
    return any(grant_matches(g, action, pipeline_id, pipeline_tags) for g in grants)


class GrantTargets:
    """Compiled targets of a grant set for ONE action.

    ``all_pipelines`` short-circuits to every pipeline in the tenant;
    otherwise the visible set is (id ∈ ``pipeline_ids``) OR (any tag ∈
    ``tags``). ``is_empty`` means no grant covers the action at all — the
    honest zero-grant empty state.
    """

    __slots__ = ("all_pipelines", "pipeline_ids", "tags")

    def __init__(
        self,
        *,
        all_pipelines: bool = False,
        pipeline_ids: set[str] | None = None,
        tags: set[str] | None = None,
    ) -> None:
        self.all_pipelines = all_pipelines
        self.pipeline_ids = pipeline_ids or set()
        self.tags = tags or set()

    @property
    def is_empty(self) -> bool:
        """True when no grant covers the action (zero visibility)."""
        return not self.all_pipelines and not self.pipeline_ids and not self.tags

    def matches(self, pipeline_id: str, pipeline_tags: list[str] | set[str]) -> bool:
        """Pure mirror of the compiled query — used by the ⊆-Cedar property test."""
        if self.all_pipelines:
            return True
        if pipeline_id in self.pipeline_ids:
            return True
        return bool(self.tags & set(pipeline_tags))


def compile_grant_targets(grants: list[PipelineGrant], action: str) -> GrantTargets:
    """Compile a grant set down to the targets that cover *action*.

    Because this reads the same grants through the same action-coverage rule
    as :func:`grants_allow`, the compiled targets can never widen past the
    per-pipeline decision (filter-visible ⊆ authorize-visible).
    """
    if action not in PIPELINE_ACTIONS:
        return GrantTargets()  # fail-closed: unknown action compiles to nothing

    all_pipelines = False
    ids: set[str] = set()
    tags: set[str] = set()
    for grant in grants:
        if not _grant_covers_action(grant, action):
            continue
        if TARGET_WILDCARD in grant.pipeline_ids:
            all_pipelines = True
        ids.update(pid for pid in grant.pipeline_ids if pid != TARGET_WILDCARD)
        tags.update(grant.tags)

    if all_pipelines:
        return GrantTargets(all_pipelines=True)
    return GrantTargets(pipeline_ids=ids, tags=tags)
