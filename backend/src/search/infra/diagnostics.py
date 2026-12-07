"""Operator-gated diagnostics for the search read path.

Env reading lives in ``infra`` by convention (see ``intent_router_gateway.is_enabled``),
so the switch lives here even though what it enables is a domain field.

WHY THESE ARE OPERATOR FLAGS AND NOT REQUEST PARAMETERS
=======================================================

A request parameter would be far more convenient — capture exactly the queries you care
about, no deploy. It is the wrong shape anyway: it would let any caller ask the service
to disclose its retrieval depth and per-channel ordering, which is competitive
configuration detail and a reconnaissance aid, and gating a parameter properly means a
permission check on a read path that has no other reason to make one. An operator flag
puts the decision where the accountability already is.
"""

from __future__ import annotations

import os

__all__ = ["CHANNEL_RANKS_ENV", "channel_ranks_enabled"]

#: Set to the literal ``"true"`` to have the plan carry each fusing channel's ranked
#: keys. Anything else — unset, ``"1"``, ``"yes"``, ``"True"`` — is off.
CHANNEL_RANKS_ENV = "SEARCH_PLAN_CHANNEL_RANKS"


def channel_ranks_enabled() -> bool:
    """Whether the plan should carry per-channel ranked keys.

    Only the exact lowercase ``"true"`` enables it. A permissive parse is the wrong
    trade for a flag that widens what a response discloses: ``"1"`` or ``"yes"`` being
    accepted means a value set carelessly, or copied from a different convention, turns
    disclosure on without anyone deciding to. Requiring one spelling makes the enabled
    state something someone typed on purpose.

    Read per call rather than cached, so flipping it takes a configuration change rather
    than a cold start — the cost is an ``os.environ`` lookup per request, against a path
    that has already made several network calls.
    """
    return os.environ.get(CHANNEL_RANKS_ENV) == "true"
