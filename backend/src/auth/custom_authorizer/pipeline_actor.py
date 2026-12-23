"""Who a pipeline node's collections call acts as (design: pipeline-run-as).

A pipeline node signs as its pipeline's own role. On a collections route the call is decided
as one of three actors, resolved here in this order:

1. **The person who started the run.** The node names its run (``X-ML-Execution-Id``); the
   run's own record says who started it (``started_by_user_id``, written by the trigger
   worker before the run starts). A run a signed-in person started always acts as them.
2. **The pipeline's run-as**, a user or a team, read from the pipeline's own row
   (``run_as_kind``, ``run_as_id``) on every call. Only the Pipelines API writes it, after
   checking that the caller may lend that actor's access.
3. **The pipeline itself**, when nobody started the run and it has no run-as.

A node never chooses its actor. The header only *names* a run: the run must belong to the
pipeline in the signing role's ``PipelineId`` tag, and the person comes from the record. The
run-as comes from the row of that same pipeline, which a node role cannot write.
``X-On-Behalf-Of-User`` from a pipeline role stays refused
(``IAMStrategy._refuse_unpermitted_actor``).

The run-as is read with a consistent read and never cached, so setting or clearing it takes
effect on the next call, in runs already in flight too.

The actor's permissions and teams are read live, so a person whose access was removed loses
it in pipelines that act as them, including runs already in flight. A person who is no
longer an active member of the tenant has no permissions at all: the call is then denied,
never decided as the pipeline itself, which could reach collections that person could not.

Every lookup that fails is a :class:`DependencyError` (API Gateway answers 503 and the node
retries), never a fall-through to another actor.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger

from models import InvalidSignatureError
from strategies.gateway_client_strategy import DependencyError, resolve_effective_access

logger = Logger(child=True)

__all__ = [
    "ACTOR_SERVICE",
    "ACTOR_TEAM",
    "ACTOR_USER",
    "EXECUTION_ID_HEADER",
    "PipelineActor",
    "default_execution_lookup",
    "default_run_as_lookup",
    "default_user_teams",
    "is_collections_route",
    "resolve_pipeline_actor",
]

#: Names the run a node's call belongs to. Kept in step with
#: ``medialake_node_core.http_client.EXECUTION_ID_HEADER`` (the layer-isolated authorizer
#: cannot import it); ``tests/guardrails/test_pipeline_run_as_parity.py`` fails on drift.
EXECUTION_ID_HEADER = "X-ML-Execution-Id"

ACTOR_USER = "user"
ACTOR_TEAM = "team"
ACTOR_SERVICE = "service"

#: Execution statuses after which a run's nodes no longer run (``ExecutionStatus``).
_ENDED = frozenset({"succeeded", "failed", "timed_out", "aborted", "cached"})

#: An execution id, a user id and a team id: bounded, and nothing that could break a key.
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,255}$")

_EXECUTIONS_TABLE_ENV = "EXECUTIONS_TABLE_NAME"
_PIPELINES_TABLE_ENV = "PIPELINES_TABLE_NAME"
_TEAMS_TABLE_ENV = "TEAMS_TABLE_NAME"


@dataclass(frozen=True)
class PipelineActor:
    """The actor of one collections call from a pipeline node."""

    kind: str
    #: The acting person (``kind == "user"``).
    user_id: str = ""
    #: The acting team (``kind == "team"``).
    team_id: str = ""
    #: The teams the actor's access counts through: the person's own, or the one run-as team.
    teams: tuple[str, ...] = ()
    #: The actor's OWN permissions, before the service ceiling narrows them. Empty for the
    #: pipeline itself, which holds the ceiling.
    permissions: tuple[str, ...] = ()
    #: Where the actor came from, for the log: ``run``, ``run_as`` or ``none``.
    source: str = "none"

    @property
    def is_service(self) -> bool:
        return self.kind == ACTOR_SERVICE


def is_collections_route(path: str) -> bool:
    """Whether ``path`` (no stage, no leading slash) is a Collections route.

    Only these routes resolve an actor. Every other call a node makes keeps acting as the
    pipeline with its full ceiling, as it always has: narrowing those to the starter's own
    permissions would fail existing pipelines on steps their starter may not do by hand.
    """
    head = (path or "").strip("/").split("/", 1)[0].lower()
    return head == "collections"


def default_execution_lookup(tenant_id: str, execution_id: str) -> dict[str, Any] | None:
    """The run's record: who started it, its pipeline and its status. One consistent read."""
    from strategies.gateway_client_strategy import _dynamodb

    table_name = os.environ.get(_EXECUTIONS_TABLE_ENV, "")
    if not table_name:
        raise RuntimeError(f"{_EXECUTIONS_TABLE_ENV} is not configured")
    return (
        _dynamodb()
        .Table(table_name)
        .get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"EXEC#{execution_id}"},
            ProjectionExpression="pipeline_id, #s, started_by_user_id",
            ExpressionAttributeNames={"#s": "status"},
            ConsistentRead=True,
        )
        .get("Item")
    )


def default_run_as_lookup(tenant_id: str, pipeline_id: str) -> dict[str, Any] | None:
    """The pipeline's row, as far as its run-as goes. One consistent read, never cached.

    ``None`` when the pipeline has no row; ``{}`` (or a row without the two attributes)
    when it has no run-as. The attribute names are the ones ``PipelineRepository`` stores
    (``tests/guardrails/test_pipeline_run_as_parity.py`` fails on drift).
    """
    from strategies.gateway_client_strategy import _dynamodb

    table_name = os.environ.get(_PIPELINES_TABLE_ENV, "")
    if not table_name:
        raise RuntimeError(f"{_PIPELINES_TABLE_ENV} is not configured")
    response = (
        _dynamodb()
        .Table(table_name)
        .get_item(
            Key={"PK": f"TENANT#{tenant_id}", "SK": f"PIPELINE#{pipeline_id}"},
            ProjectionExpression="pipeline_id, run_as_kind, run_as_id",
            ConsistentRead=True,
        )
    )
    return response.get("Item")


def default_user_teams(tenant_id: str, user_id: str) -> list[str]:
    """The person's active teams in the tenant, from Teams' per-member row.

    The same row the token's ``custom:teams`` claim is built from
    (``auth/pre_token_gen``), read now instead of at sign-in.
    """
    from strategies.gateway_client_strategy import _dynamodb

    table_name = os.environ.get(_TEAMS_TABLE_ENV, "")
    if not table_name:
        raise RuntimeError(f"{_TEAMS_TABLE_ENV} is not configured")
    item = (
        _dynamodb()
        .Table(table_name)
        .get_item(
            Key={"PK": f"TENANT#{tenant_id}#USER#{user_id}", "SK": "TEAMS"},
            ProjectionExpression="team_ids",
            ConsistentRead=True,
        )
        .get("Item")
    ) or {}
    return sorted(str(t) for t in (item.get("team_ids") or []) if t)


def _starter(
    *,
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
    execution_lookup: Callable[[str, str], dict[str, Any] | None],
) -> str:
    """The person who started the named run, or ``""`` when nobody did."""
    if not execution_id:
        return ""
    if not _ID.match(execution_id):
        raise InvalidSignatureError("The run a pipeline call names is not a valid id")
    try:
        row = execution_lookup(tenant_id, execution_id)
    except Exception as exc:  # noqa: BLE001 - a lookup fault is a dependency fault
        raise DependencyError("the pipeline run lookup failed") from exc
    if not row:
        # A run nobody started may have no record yet: its record is written after it
        # starts. A run a person started always has one, written before it starts.
        return ""
    row_pipeline = str(row.get("pipeline_id") or "").strip()
    if row_pipeline and row_pipeline != pipeline_id:
        logger.error(
            "Pipeline node named a run of another pipeline",
            extra={"caller_pipeline_id": pipeline_id, "run_pipeline_id": row_pipeline},
        )
        raise InvalidSignatureError("The run does not belong to the calling pipeline")
    starter = str(row.get("started_by_user_id") or "").strip()
    if not starter:
        return ""
    if not row_pipeline:
        raise InvalidSignatureError("The run's record does not name its pipeline")
    if str(row.get("status") or "").lower() in _ENDED:
        raise InvalidSignatureError("The run a pipeline call names has ended")
    if not _ID.match(starter):
        raise InvalidSignatureError("The run's record names no valid person")
    return starter


def resolve_pipeline_actor(
    *,
    tenant_id: str,
    pipeline_id: str,
    execution_id: str,
    execution_lookup: Callable[[str, str], dict[str, Any] | None],
    run_as_lookup: Callable[[str, str], dict[str, Any] | None],
    member_role: Callable[[str, str], str | None],
    user_teams: Callable[[str, str], Iterable[str]],
    read: Callable[[list[tuple[str, str]]], list[dict[str, Any]]],
) -> PipelineActor:
    """The actor of a collections call from the node role of ``pipeline_id``.

    Raises:
        InvalidSignatureError: the named run is another pipeline's, has ended or is
            malformed, the calling pipeline has no row, or its stored run-as is not a
            valid run-as.
        DependencyError: a lookup failed. Never a fall-through to a weaker or stronger actor.
    """
    starter = _starter(
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        execution_id=(execution_id or "").strip(),
        execution_lookup=execution_lookup,
    )
    if starter:
        return _person(tenant_id, starter, "run", member_role, user_teams, read)
    run_as_kind, run_as_id = _stored_run_as(tenant_id, pipeline_id, run_as_lookup)
    if not run_as_kind and not run_as_id:
        return PipelineActor(kind=ACTOR_SERVICE)
    if run_as_kind not in (ACTOR_USER, ACTOR_TEAM) or not _ID.match(run_as_id):
        # Half a run-as, or one this code does not know: refused, never read as "none",
        # which would act as the pipeline itself.
        logger.error(
            "Pipeline row carries an invalid run-as",
            extra={"caller_pipeline_id": pipeline_id, "run_as_kind": run_as_kind},
        )
        raise InvalidSignatureError("The pipeline's run-as is not valid")
    if run_as_kind == ACTOR_USER:
        return _person(tenant_id, run_as_id, "run_as", member_role, user_teams, read)
    try:
        permissions = resolve_effective_access(
            tenant_id=tenant_id, user_id=None, teams=[run_as_id], read=read
        )
    except Exception as exc:  # noqa: BLE001
        raise DependencyError("the run-as team's permission read failed") from exc
    return PipelineActor(
        kind=ACTOR_TEAM,
        team_id=run_as_id,
        teams=(run_as_id,),
        permissions=tuple(permissions),
        source="run_as",
    )


def _stored_run_as(
    tenant_id: str,
    pipeline_id: str,
    run_as_lookup: Callable[[str, str], dict[str, Any] | None],
) -> tuple[str, str]:
    """The run-as on the calling pipeline's row, as ``(kind, id)``; two empty strings for none.

    A pipeline with no row is refused: a role that outlived its pipeline acts as nothing,
    and "no row" is never read as "no run-as", which would act as the pipeline itself.
    """
    try:
        row = run_as_lookup(tenant_id, pipeline_id)
    except Exception as exc:  # noqa: BLE001 - a lookup fault is a dependency fault
        raise DependencyError("the pipeline's run-as lookup failed") from exc
    if row is None:
        logger.error(
            "Pipeline node role names a pipeline that has no row",
            extra={"caller_pipeline_id": pipeline_id},
        )
        raise InvalidSignatureError("The calling pipeline does not exist")
    return str(row.get("run_as_kind") or "").strip(), str(row.get("run_as_id") or "").strip()


def _person(
    tenant_id: str,
    user_id: str,
    source: str,
    member_role: Callable[[str, str], str | None],
    user_teams: Callable[[str, str], Iterable[str]],
    read: Callable[[list[tuple[str, str]]], list[dict[str, Any]]],
) -> PipelineActor:
    """A person as the actor, with their role, teams and permissions as they are now."""
    try:
        role = member_role(tenant_id, user_id)
    except Exception as exc:  # noqa: BLE001
        raise DependencyError("the acting person's membership read failed") from exc
    if not role:
        # Not an active member any more (or never one): no permissions, so every route's
        # capability check denies. Their teams are not read.
        logger.warning(
            "Pipeline actor is not an active member of the tenant",
            extra={"actor_source": source},
        )
        return PipelineActor(kind=ACTOR_USER, user_id=user_id, source=source)
    try:
        teams = tuple(t for t in user_teams(tenant_id, user_id) if t)
        permissions = resolve_effective_access(
            tenant_id=tenant_id, user_id=user_id, teams=teams, read=read, role=role
        )
    except Exception as exc:  # noqa: BLE001
        raise DependencyError("the acting person's permission read failed") from exc
    return PipelineActor(
        kind=ACTOR_USER,
        user_id=user_id,
        teams=teams,
        permissions=tuple(permissions),
        source=source,
    )
