"""Retired node versions are refused with their replacement named (PIPE_036).

``extensions/nodes/retired.yaml`` lists node versions that call an API the platform no
longer serves; the catalog seeder marks them ``deprecated`` with ``replaced_by``. Three
places then refuse a pipeline that would run one:

- save/validate, for every instance (existing ones too, unlike PIPE_015);
- range resolution, when every version a range admits is retired;
- the deploy worker, for a pipeline saved before the version was retired.
"""

from __future__ import annotations

import pytest
from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.validation import (
    validate_no_new_deprecated_placements,
    validate_no_retired_pins,
)

from tests.pipelines.test_ecs_fargate_provisioning import _FakeNodesTable

RETIRED = {
    "deprecated": True,
    "replaced_by": "1.2.1",
    "version": "1.2.0",
    "deprecation_message": "Retired: It calls a removed route. Use 1.2.1 or later.",
}


def _node(instance_id: str, version: str | None = "1.2.0", version_range: str | None = None):
    return NodeConfig(
        instance_id=instance_id,
        node_type="collect-entities",
        alias=instance_id,
        category=NodeCategory.MEDIA_PROCESSING,
        execution_pattern=ExecutionPattern.LAMBDA,
        version=version,
        version_range=version_range,
    )


class TestValidation:
    def test_a_retired_pin_names_the_replacement(self):
        result = validate_no_retired_pins([_node("collect")], {"collect-entities": RETIRED})
        assert [e.code for e in result.errors] == ["PIPE_036"]
        message = result.errors[0].message
        assert "pinned to version 1.2.0, which is retired" in message
        assert "Change it to 1.2.1 or later." in message
        assert "It calls a removed route." in message

    def test_one_error_per_node_type(self):
        nodes = [_node("a"), _node("b")]
        result = validate_no_retired_pins(nodes, {"collect-entities": RETIRED})
        assert len(result.errors) == 1

    def test_the_replacement_itself_passes(self):
        live = {"deprecated": False, "version": "1.2.1"}
        result = validate_no_retired_pins([_node("a", "1.2.1")], {"collect-entities": live})
        assert result.errors == []

    def test_admin_deprecation_without_replacement_is_not_a_retirement(self):
        deprecated = {"deprecated": True, "version": "1.2.0"}
        result = validate_no_retired_pins([_node("a")], {"collect-entities": deprecated})
        assert result.errors == []

    def test_pipe_015_leaves_retired_versions_to_pipe_035(self):
        result = validate_no_new_deprecated_placements(
            [_node("a")], {"collect-entities": RETIRED}, existing_instance_ids=set()
        )
        assert result.errors == []

    def test_an_existing_instance_is_refused_too(self):
        from domain.validation import validate_pipeline_configuration

        result = validate_pipeline_configuration(
            [_node("collect")],
            [],
            "my-pipeline",
            node_definitions={"collect-entities": RETIRED},
            known_node_types={"collect-entities"},
            existing_instance_ids={"collect"},
        )
        assert "PIPE_036" in [e.code for e in result.errors]


class _FakeCatalog:
    def __init__(self, versions, records):
        self._versions = versions
        self._records = records

    def list_versions(self, node_id):
        return list(self._versions[node_id])

    def get_node(self, node_id, version=None):
        return self._records[(node_id, version)]


@pytest.mark.real_catalog
class TestRangeResolution:
    @pytest.fixture
    def resolve(self, monkeypatch):
        from infra import catalog_client as cc

        from pipelines.api.routes._catalog import resolve_node_version_ranges

        def _run(nodes, versions, records):
            monkeypatch.setattr(cc, "get_catalog_client", lambda: _FakeCatalog(versions, records))
            return resolve_node_version_ranges(nodes)

        return _run

    def test_a_patch_range_moves_to_the_replacement(self, resolve):
        nodes = [_node("collect")]
        # list_versions already excludes deprecated (retired) versions.
        resolve(nodes, {"collect-entities": ["1.2.1"]}, {})
        assert nodes[0].version == "1.2.1"

    def test_a_range_with_only_retired_versions_reports_pipe_035(self, resolve):
        nodes = [_node("collect", "1.1.2")]
        records = {
            ("collect-entities", "1.1.2"): {**RETIRED, "version": "1.1.2"},
        }
        with pytest.raises(BadRequestError) as exc:
            resolve(nodes, {"collect-entities": ["1.2.1"]}, records)
        assert "PIPE_036" in str(exc.value)
        assert "Change it to 1.2.1 or later." in str(exc.value)

    def test_an_unretired_unresolvable_range_keeps_the_generic_error(self, resolve):
        nodes = [_node("collect", "1.1.2")]
        records = {("collect-entities", "1.1.2"): {"deprecated": False, "version": "1.1.2"}}
        with pytest.raises(BadRequestError) as exc:
            resolve(nodes, {"collect-entities": ["1.2.1"]}, records)
        assert "PIPE_NODE_RANGE_UNRESOLVABLE" in str(exc.value)


_ROWS = {
    "NODE#collect-entities": {
        "node_id": "collect-entities",
        "entity_type": "NodeDefinition",
        "latest_version": "1.2.1",
        "execution_pattern": "lambda",
    },
    "NODE#collect-entities#VERSION#1.2.0": {
        "node_id": "collect-entities",
        "entity_type": "NodeVersion",
        "version": "1.2.0",
        "execution_pattern": "lambda",
        "deprecated": True,
        "replaced_by": "1.2.1",
        "deprecation_message": "Retired: It calls a removed route. Use 1.2.1 or later.",
    },
    "NODE#collect-entities#VERSION#1.2.1": {
        "node_id": "collect-entities",
        "entity_type": "NodeVersion",
        "version": "1.2.1",
        "execution_pattern": "lambda",
    },
}


class TestDeployWorker:
    @pytest.fixture
    def handler(self, monkeypatch):
        import boto3

        import pipelines.workers.deploy_pipeline.handler as h

        monkeypatch.setenv("NODES_TABLE", "nodes-table")
        monkeypatch.setattr(boto3, "client", lambda *_a, **_kw: _FakeNodesTable(_ROWS))
        return h

    def test_a_retired_pin_fails_the_deploy_naming_the_replacement(self, handler):
        with pytest.raises(handler.DeployError) as exc:
            handler._fetch_node_definitions({"collect-entities"}, {"collect-entities": "1.2.0"})
        assert exc.value.code == "PIPE_036"
        assert "Change it to 1.2.1 or later." in str(exc.value)

    def test_the_replacement_deploys(self, handler, monkeypatch):
        items = handler._batch_fetch_node_versions(
            {"collect-entities"}, {"collect-entities": "1.2.1"}
        )
        assert "retired" not in items["collect-entities"]
        handler._refuse_retired_pins(items)  # does not raise
