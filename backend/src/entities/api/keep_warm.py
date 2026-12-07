"""Keep the entities API and its graph path warm between reads.

On a test deployment the first relationship-graph read after a quiet spell took 5-7 s (20-45 min
idle) and 18 s (about 3 h idle), against 0.3-0.8 s once warm. Two things had gone cold:

* Neptune. After about 5-20 minutes without queries its first queries are slow in every
  phase, a one-row lookup included: IAM authentication 2-4 s, parsing 0.7 s, execution
  1.3-1.7 s. The buffer cache stayed at 100%, so it is engine warm-up, not data.
* This Lambda, reclaimed after about 15-20 minutes idle: about 2 s to start and about
  2 s more for its first request.

A query every 4 minutes from elsewhere kept Neptune warm, but the read still took 5.3 s
because this function was cold. So the schedule invokes THIS function, and the warm-up
runs the graph read's own steps: the entity row read and one hop of the graph walk, with
the same query text, so Neptune's parse cache holds the real shape.

The ids are sentinels that match nothing, so the warm-up reads no tenant's data. A
failure is logged and swallowed: a missed warm-up costs one slow read, never an error.
"""

from __future__ import annotations

import time
from typing import Any

#: The ``action`` the schedule sends as the invocation payload.
KEEP_WARM_ACTION = "entities-keep-warm"

#: Matches no entity in any tenant; the tenant is reserved and holds no rows.
_SENTINEL_ENTITY_ID = "entity-keep-warm"
_SENTINEL_TENANT_ID = "keep-warm"


def is_keep_warm(event: Any) -> bool:
    """Whether this invocation is the scheduled warm-up, not an API request."""
    return isinstance(event, dict) and event.get("action") == KEEP_WARM_ACTION


def keep_warm(logger) -> dict[str, Any]:
    """Run the graph read's steps against sentinel ids. Never raises."""
    from routes.get_entity_graph import _gateway, _repository
    from routes.graph_common import EDGE_PAGE_SIZE, MAX_GRAPH_NODES

    timings: dict[str, int] = {}
    errors: dict[str, str] = {}

    def step(name: str, fn) -> None:
        started = time.perf_counter()
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 - a warm-up must never fail the schedule
            errors[name] = type(exc).__name__
        timings[name] = int((time.perf_counter() - started) * 1000)

    step("entity_row", lambda: _repository.get(_SENTINEL_TENANT_ID, _SENTINEL_ENTITY_ID))
    step(
        "graph_hop",
        lambda: _gateway.get_entity_graph(
            entity_id=_SENTINEL_ENTITY_ID,
            tenant_id=_SENTINEL_TENANT_ID,
            hops=1,
            edge_page_size=EDGE_PAGE_SIZE,
            max_nodes=MAX_GRAPH_NODES,
        ),
    )
    result = {"warmed": not errors, "ms": timings, "errors": errors}
    if errors:
        logger.warning("Entities keep-warm step failed", extra=result)
    else:
        logger.info("Entities keep-warm", extra=result)
    return result
