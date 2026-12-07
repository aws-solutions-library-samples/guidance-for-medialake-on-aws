"""Shared test fixtures for search tests.

Mirrors the Lambda packaging layout so the search domain's bare imports
resolve: ``from domain.query_builder import ...`` / ``from infra.search_gateway
import ...`` (domain/ + infra/ live in the domain-search layer) and ``from models
import ...`` (api/ is the function root). The root backend conftest already
puts ``backend/src`` and the shared-utilities layer on ``sys.path``.
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock

import pytest

# ---------------------------------------------------------------------------
# sys.path — Lambda-style direct imports (domain.*, infra.*, models, handler)
# ---------------------------------------------------------------------------

_search_src = str(Path(__file__).resolve().parents[1].parent / "src" / "search")
if _search_src not in sys.path:
    sys.path.insert(0, _search_src)

_search_api_src = str(Path(__file__).resolve().parents[1].parent / "src" / "search" / "api")
if _search_api_src not in sys.path:
    sys.path.insert(0, _search_api_src)

# ---------------------------------------------------------------------------
# Stub opensearch_client / opensearchpy if the real packages aren't installed
# (the gateway imports opensearchpy.exceptions at module load).
# ---------------------------------------------------------------------------

if importlib.util.find_spec("opensearch_client") is None:
    oc = ModuleType("opensearch_client")
    oc.get_client = MagicMock()
    sys.modules["opensearch_client"] = oc

if importlib.util.find_spec("opensearchpy") is None:
    ospy = ModuleType("opensearchpy")
    ospy_exc = ModuleType("opensearchpy.exceptions")
    ospy_exc.AuthorizationException = type("AuthorizationException", (Exception,), {})
    ospy_exc.OpenSearchException = type("OpenSearchException", (Exception,), {})
    ospy.exceptions = ospy_exc
    sys.modules["opensearchpy"] = ospy
    sys.modules["opensearchpy.exceptions"] = ospy_exc

# Default env vars read at module import time. ``SEARCH_CONFIG_TABLE_NAME`` /
# ``SCHEMA_TABLE_NAME`` back the flag-driven SEARCHCONFIG projection —
# the query builder + projection store read them at import/first-use.
#
# ``SEARCH_INDEX_NAME`` is what ``api/handler.py``'s readiness check pings. It must
# name an alias that EXISTS, and it must be the one deployment sets — see
# ``infra/stacks/search_service_stack.py``, which sets
# ``OsConst.ASSET_SEARCH_READ_ALIAS``. It read ``content-search-read`` here, an alias
# retired with the unified projection: a health check against a nonexistent alias is
# not a passing check, it is a failing one, and a test default that disagrees with
# deployment cannot catch that. ``test_search_index_env_default.py`` pins the two
# together.
os.environ.setdefault("SEARCH_INDEX_NAME", "asset-search-read")
os.environ.setdefault("SEARCH_CONFIG_TABLE_NAME", "test-search-config-table")
os.environ.setdefault("SCHEMA_TABLE_NAME", "test-schema-table")
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "search")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "search")


@pytest.fixture
def lambda_context():
    """Mock Lambda context for handler invocations."""
    ctx = MagicMock()
    ctx.function_name = "test-function"
    ctx.memory_limit_in_mb = 128
    ctx.invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:test"
    ctx.aws_request_id = "test-request-id"
    ctx.get_remaining_time_in_millis.return_value = 30000
    return ctx


def stub_channel_fanout(gateway, result_provider, store=None):
    """Make a fully-patched ``search_gateway`` behave like the real channel fan-out.

    The route dispatches its channels through ``execute_channels``, materializes an ordering,
    and then renders a page by fetching documents BY ID. A ``MagicMock`` gateway has to
    honour every one of those or the route reads hits off a mock. Four properties matter and
    are reproduced rather than faked:

    * ``execute_channels`` returns ONE outcome per request, in request order, and a request
      that is not dispatchable comes back ``skipped`` with its reason. A stub that returned
      only the dispatched outcomes would let a test pass while the plan silently lost every
      channel that did not run.
    * ``result_of`` shapes one outcome into counts and facets.
    * ``fetch_documents`` answers by ``doc_id``, because that is how a page is rendered from
      a materialized ordering — on a cache hit the route has ids and nothing else.
    * ``store.load`` MISSES by default, so a test exercises the full pipeline rather than
      whatever a previous test cached.

    Args:
        gateway: The patched ``search_gateway`` module mock.
        result_provider: Zero-argument callable returning the result dict to shape from.
            Its ``items`` must carry ``doc_id`` — the real projections write one, and a row
            without it is a row no page can render.
        store: The patched ``result_set_store`` mock, when the test patched one.
    """
    from domain.channel_execution import channel_ok, channel_skipped

    def _execute_channels(requests, **_kw):
        outcomes = []
        for request in requests:
            if request.dispatchable:
                staged = result_provider()
                outcomes.append(
                    channel_ok(
                        request.channel_id,
                        request.index,
                        documents=staged.get("items") or [],
                        sort_values=staged.get("sort_values") or [],
                        total=staged.get("total") or 0,
                    )
                )
            else:
                outcomes.append(
                    channel_skipped(
                        request.channel_id,
                        request.index,
                        reason=request.skip_reason,
                        detail=request.skip_detail,
                    )
                )
        return tuple(outcomes)

    def _fetch_documents(refs, **_kw):
        staged = result_provider()
        by_id = {
            str(item.get("doc_id")): item
            for item in (staged.get("items") or [])
            if item.get("doc_id")
        }
        return {doc_id: by_id[doc_id] for _index, doc_id in refs if doc_id in by_id}

    gateway.execute_channels.side_effect = _execute_channels
    gateway.result_of.side_effect = lambda _outcome, **_kw: result_provider()
    gateway.fetch_documents.side_effect = _fetch_documents
    if store is not None:
        # A MISS by default. Returning a MagicMock would make the route page a mock's rows,
        # and returning a stale set would make one test's ordering leak into another's.
        store.load.return_value = None
        store.save.return_value = True


def dispatched_request(gateway):
    """The single ``ChannelRequest`` the route dispatched."""
    requests = gateway.execute_channels.call_args.args[0]
    return next(r for r in requests if r.dispatchable)


def dispatched_body(gateway):
    """The compiled OpenSearch body the route dispatched."""
    return dispatched_request(gateway).body
