"""Block provenance crosses the pipelines API boundary, and changes nothing that runs.

`NodeConfigRequest` forbids extra keys, so before these fields were declared a
save carrying `blockInstanceId` would have been refused outright — or, on a path
that dropped unknown keys first, silently ungrouped. Both request shapes the
canvas actually sends are pinned (camelCase from the browser, snake_case from a
template body), plus the claim that provenance is lineage only: it never reaches
the configuration the step digest is computed over.
"""

from __future__ import annotations

import pytest
from domain.step_reuse import compute_config_digest

_BASE = {
    "instance_id": "n_a1b2c3d4",
    "node_type": "wait-for-async-job",
    "alias": "wait_align",
    "category": "flow",
    "execution_pattern": "lambda",
    "configuration": {"timeout_seconds": 10800},
    "version": "1.0.0",
}


@pytest.fixture(params=["create", "update", "validate"])
def request_model(request):
    if request.param == "create":
        from pipelines.api.routes.create_pipeline import NodeConfigRequest
    elif request.param == "update":
        from pipelines.api.routes.update_pipeline import NodeConfigRequest
    else:
        from pipelines.api.routes.validate_pipeline import NodeConfigRequest
    return NodeConfigRequest


class TestTheBoundaryAcceptsIt:
    def test_camelcase_from_the_canvas(self, request_model):
        node = request_model.model_validate(
            {
                **_BASE,
                "blockInstanceId": "inst-1",
                "sourceBlockId": "async-align-words",
                "sourceBlockVersion": "1.0.0",
            }
        )
        assert node.block_instance_id == "inst-1"
        assert node.source_block_id == "async-align-words"
        assert node.source_block_version == "1.0.0"

    def test_snake_case_from_a_template_body(self, request_model):
        node = request_model.model_validate(
            {**_BASE, "block_instance_id": "inst-1", "source_block_id": "async-align-words"}
        )
        assert node.block_instance_id == "inst-1"

    def test_a_node_no_block_placed_needs_nothing(self, request_model):
        node = request_model.model_validate(_BASE)
        assert node.block_instance_id is None and node.source_block_id is None


class TestItReachesTheStoredNode:
    def test_create_maps_it_onto_the_domain_node(self):
        from pipelines.api.routes.create_pipeline import NodeConfigRequest, _to_domain_nodes

        req = NodeConfigRequest.model_validate(
            {
                **_BASE,
                "blockInstanceId": "inst-1",
                "sourceBlockId": "async-align-words",
                "sourceBlockVersion": "1.0.0",
            }
        )
        [domain] = _to_domain_nodes([req])
        assert (domain.block_instance_id, domain.source_block_id, domain.source_block_version) == (
            "inst-1",
            "async-align-words",
            "1.0.0",
        )


class TestItIsLineageOnly:
    def test_the_step_digest_is_blind_to_it(self):
        from pipelines.api.routes.create_pipeline import NodeConfigRequest, _to_domain_nodes

        plain, grouped = _to_domain_nodes(
            [
                NodeConfigRequest.model_validate(_BASE),
                NodeConfigRequest.model_validate(
                    {**_BASE, "blockInstanceId": "inst-1", "sourceBlockId": "x"}
                ),
            ]
        )
        # Provenance sits on the NODE, never in `configuration`, so two nodes that
        # differ only in which block placed them resolve to the same digest and
        # reuse each other's step results.
        assert compute_config_digest(plain.configuration) == compute_config_digest(
            grouped.configuration
        )
        assert "block_instance_id" not in grouped.configuration


def test_member_and_applied_preset_travel_too():
    from pipelines.api.routes.create_pipeline import NodeConfigRequest, _to_domain_nodes

    [n] = _to_domain_nodes(
        [
            NodeConfigRequest.model_validate(
                {
                    **_BASE,
                    "blockInstanceId": "i",
                    "blockMemberId": "m2",
                    "blockPresetId": "interview",
                }
            )
        ]
    )
    assert (n.block_member_id, n.block_preset_id) == ("m2", "interview")
