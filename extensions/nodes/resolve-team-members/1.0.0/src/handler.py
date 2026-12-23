"""resolve-team-members 1.0.0: the members of one or more teams, as user ids.

Reads ``GET /teams/{id}/members`` for each team, every page. Members are de-duplicated
across teams, in the order first seen. Emails are left out unless ``include_email`` is on
(plan Q23): a node passes on only what it was asked for.

More than 500 members (one team, or all teams together) fails the step instead of cutting
the list short, because a partial member list reads as a whole one downstream. A team that
does not exist is listed in ``missing_team_ids``; ``fail_when_missing`` fails the step on it.
Read-only, as the ``pipeline-node`` service, which holds ``teams.members:list``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.teams import MAX_TEAM_MEMBERS, list_team_members  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    node_handler,
)

__all__ = ["handler"]

logger = logging.getLogger(__name__)

#: Teams per step; each is at least one read.
MAX_TEAMS = 50


def _team_ids(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                value = json.loads(text)
            except json.JSONDecodeError as exc:
                raise NodePermanentError(f"team_ids is not a JSON list: {exc}") from exc
        else:
            value = text.split(",")
    if not isinstance(value, list):
        raise NodePermanentError(f"team_ids must be a list of ids, got {type(value).__name__}.")
    out: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise NodePermanentError(f"team_ids holds a non-string value: {raw!r}.")
        if raw.strip():
            out.append(raw.strip())
    return list(dict.fromkeys(out))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:  # noqa: ARG001 — config-driven
    """Read every team's members and route by whether any team was found."""
    config = ctx.config or {}
    if ctx.http is None:
        raise NodePermanentError("resolve-team-members needs ctx.http; none is configured.")
    include_email = read_flag(config, "include_email")
    teams = _team_ids(config.get("team_ids"))
    if not teams:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError("No team to read: team_ids is empty.")
        data = {"members": [], "count": 0, "team_ids": [], "missing_team_ids": []}
        return NodeOutput(data=data, routing_key="not_found")
    if len(teams) > MAX_TEAMS:
        raise NodePermanentError(f"At most {MAX_TEAMS} teams per step; got {len(teams)}.")

    members: dict[str, dict[str, str]] = {}
    found: list[str] = []
    missing: list[str] = []
    for team_id in teams:
        rows = list_team_members(ctx.http, team_id, include_email=include_email)
        if rows is None:
            missing.append(team_id)
            continue
        found.append(team_id)
        for row in rows:
            members.setdefault(row["user_id"], row)
        if len(members) > MAX_TEAM_MEMBERS:
            raise NodePermanentError(
                f"The teams have more than {MAX_TEAM_MEMBERS} members together; "
                "nothing was returned."
            )

    if missing and read_flag(config, "fail_when_missing"):
        raise NodePermanentError(f"{len(missing)} of {len(teams)} teams not found: {missing}.")

    (ctx.logger or logger).info(
        "TEAM_MEMBERS_RESOLVED",
        extra={
            "teams": len(teams),
            "found": len(found),
            "missing_count": len(missing),
            "members": len(members),
            "include_email": include_email,
        },
    )
    data = {
        "members": list(members.values()),
        "count": len(members),
        "team_ids": found,
        "missing_team_ids": missing,
    }
    # Literal keys: the exclusive-output registry test reads them from the source.
    if found:
        return NodeOutput(data=data, routing_key="members")
    return NodeOutput(data=data, routing_key="not_found")
