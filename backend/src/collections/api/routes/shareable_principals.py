"""Directory route — ``/collections/shareable-principals``.

Backs the share dialog's people/team picker.

This endpoint exists so that **choosing** who to share with does not require the
authority to **enumerate** the tenant. ``GET /users`` and ``GET /teams`` are gated
on ``users:list`` / ``teams:list``, which are administrative capabilities; sharing
a collection is gated on ``collections.members:add``. Without this route, an
authorised collection owner who is not also a user administrator sees an empty
picker and has to type raw opaque ids — which is exactly the failure this replaces.

The directory read is therefore performed by the service, on its own identity, and
returns only the minimal projection a picker needs. See
``collections/infra/directory_client.py`` for the authority model, and the
``collections-service`` entry in ``_seed_service_registry``
(``infra/stacks/api_stack.py``) for its capability ceiling.

Route ordering: this literal path is a sibling of ``/collections/<collection_id>``.
It is declared in a module imported BEFORE ``manage_collections`` so the literal
wins, and ``shareable-principals`` is registered in the authorizer's
``collection_literals`` so the resource resolver does not try to fetch a collection
by that name and fail closed. Both are required — one without the other still 403s.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger
from dependencies import tenant_id
from handler import app, tracer
from infra.directory_client import list_shareable_teams, list_shareable_users

from shared_utilities import json_response

logger = Logger(child=True)


@app.get("/collections/shareable-principals")
@tracer.capture_method
def list_shareable_principals():
    """List the users and teams a collection can be shared with.

    Returns users and teams as separate lists so the picker can group them; a
    single flat list would force the client to re-derive the kind, and the kind is
    what determines the ``principalType`` on the subsequent share call.
    """
    tenant = tenant_id()
    users, users_truncated = list_shareable_users(tenant)
    teams, teams_truncated = list_shareable_teams(tenant)
    truncated = users_truncated or teams_truncated

    logger.info(
        "Listed shareable principals",
        extra={
            "user_count": len(users),
            "team_count": len(teams),
            "truncated": truncated,
        },
    )
    # ``truncated`` is reported so the picker can say the list is partial. Without it a
    # search that misses somebody is indistinguishable from that person not existing.
    return json_response({"users": users, "teams": teams, "truncated": truncated})
