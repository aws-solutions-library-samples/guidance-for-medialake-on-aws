"""wait-for-async-job's declared output_schema holds against what the router writes.

wait-for-async-job only REGISTERS a wait; its output.json is written by the async-job
router when the provider's completion event arrives (``_build_success_output``). So
the contract check lives with that code: both directions, over the real builder.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from pipelines.workers.async_job_router import handler as router

REPO = Path(__file__).resolve().parents[3]

# Loaded by file path: the node-middleware layer is not on this suite's path, and
# output_contract is stdlib-only by design (the trigger schema test does the same).
_spec = importlib.util.spec_from_file_location(
    "_async_completion_output_contract",
    REPO / "layers/node-middleware-python/python/medialake_node_core/output_contract.py",
)
_contract = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_contract)
assert_output_matches_manifest = _contract.assert_output_matches_manifest
load_manifest = _contract.load_manifest
MANIFEST = load_manifest(REPO / "extensions/nodes/wait-for-async-job/1.0.0/node-manifest.json")

PENDING = {
    "event_source": "aws.mediaconvert",
    "job_id": "1790397248936-mwikta",
    "metadata": json.dumps(
        {
            "source_asset_id": "asset-1",
            "request_snapshot_uri": "s3://data/exec/nodes/n_submit/request.json",
            "output_paths": {"output_bucket": "data"},
        }
    ),
}
EVENT = {
    "detail": {
        "outputGroupDetails": [
            {
                "outputDetails": [
                    {"outputFilePaths": ["s3://data/exec/outputs/00_proxy/in_proxy.mp4"]}
                ]
            }
        ]
    }
}


def test_the_declaration_matches_the_completion_the_router_writes():
    data = router._build_success_output(PENDING, EVENT, "s3://data/exec/terminal_event.json")
    # external_result is added only for a validated media-lake.nodes producer.
    assert_output_matches_manifest(
        data, MANIFEST, absent_ok=("external_result",), label="wait-for-async-job completion"
    )
    assert data["output_paths"]["proxy_uri"].endswith("in_proxy.mp4")


# --- wait-for-callback ------------------------------------------------------------
# Its handler only delivers the callback URL and registers the wait. The Result output
# is the router's completion, plus the screened ``external_result`` the caller posted;
# the Timed Out output is written by the compiled state machine.

_CALLBACK_PENDING = {
    "event_source": "media-lake.nodes",
    "job_id": "cb_0123456789abcdef0123456789abcdef",
    "metadata": json.dumps({"node": "wait-for-callback"}),
}
_CALLBACK = load_manifest(REPO / "extensions/nodes/wait-for-callback/1.0.0/node-manifest.json")


def test_wait_for_callback_result_matches_the_completion_the_router_writes():
    data = router._build_success_output(_CALLBACK_PENDING, {}, "s3://data/exec/terminal_event.json")
    # What the router adds for a validated media-lake.nodes completion (handler.py).
    data["external_result"] = {"approved": True}
    assert_output_matches_manifest(data, _CALLBACK, handle="result", label="callback resumed")
    assert data["job_handle"]["job_id"] == _CALLBACK_PENDING["job_id"]


def test_wait_for_callback_timed_out_matches_what_the_state_machine_writes():
    from tests.pipelines.infra.test_sfn_routing_characterization import _compile, _edge, _node
    from tests.pipelines.infra.test_sfn_wait_for_callback import _wait

    nodes = [_node("a"), _wait(), _node("ok"), _node("late")]
    edges = [_edge("a", "w"), _edge("w", "ok", "result"), _edge("w", "late", "timed_out")]
    written = _compile(nodes, edges)["States"]["w__timed_out"]["Parameters"]["output"]["data"]
    # ``key.$`` is a JSONPath the state fills at run time; the key it writes is ``key``.
    data = {key.removesuffix(".$"): value for key, value in written.items()}
    assert_output_matches_manifest(data, _CALLBACK, handle="timed_out", label="timed out")
