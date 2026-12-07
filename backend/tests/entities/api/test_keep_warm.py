"""The scheduled keep-warm invocation of the entities API Lambda."""

from __future__ import annotations

from unittest.mock import MagicMock, patch


def _event():
    from keep_warm import KEEP_WARM_ACTION

    return {"action": KEEP_WARM_ACTION}


def test_the_schedule_runs_the_graph_read_steps_not_the_api():
    from api.handler import handler

    with (
        patch("routes.get_entity_graph._gateway") as gateway,
        patch("routes.get_entity_graph._repository") as repo,
        patch("handler.app.resolve") as resolve,
    ):
        result = handler(_event(), MagicMock())

    resolve.assert_not_called()
    assert result["warmed"] is True
    assert set(result["ms"]) == {"entity_row", "graph_hop"}
    # The same walk the graph route runs, so Neptune caches the real query shape;
    # sentinel ids, so no tenant's data is read.
    kwargs = gateway.get_entity_graph.call_args.kwargs
    assert (kwargs["hops"], kwargs["edge_page_size"], kwargs["max_nodes"]) == (1, 25, 500)
    assert kwargs["tenant_id"] == "keep-warm" and kwargs["entity_id"] == "entity-keep-warm"
    repo.get.assert_called_once_with("keep-warm", "entity-keep-warm")


def test_a_failed_step_is_reported_never_raised():
    from api.handler import handler

    with (
        patch("routes.get_entity_graph._gateway") as gateway,
        patch("routes.get_entity_graph._repository"),
    ):
        gateway.get_entity_graph.side_effect = TimeoutError("neptune")
        result = handler(_event(), MagicMock())

    assert result["warmed"] is False
    assert result["errors"] == {"graph_hop": "TimeoutError"}


def test_an_api_request_is_not_mistaken_for_the_schedule():
    from keep_warm import is_keep_warm

    assert not is_keep_warm({"httpMethod": "GET", "path": "/entities"})
    assert not is_keep_warm({"action": "purge-sweep"})
    assert not is_keep_warm(None)
