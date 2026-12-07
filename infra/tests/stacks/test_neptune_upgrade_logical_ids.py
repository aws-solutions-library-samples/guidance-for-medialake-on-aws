"""The Neptune platform keeps the logical ids main has deployed since fdd6cd81c.

Main's fdd6cd81c (2026-10-29) replaced Neptune Analytics with Neptune Serverless
and renamed the DataPlaneStack construct from ``NeptuneAnalytics`` to ``Neptune``.
A branch still based on the older code later set the id back to
``NeptuneAnalytics`` so its own older environment could upgrade, and that change
reached main with the branch. Every environment deployed from main in between
then failed to upgrade: the children keep fixed physical names (the graph-sync
and identity-resolution workers, their log groups and alarms, the Neptune
cluster's SSM parameters and alarms), so a new logical id asks CloudFormation to
create a second copy and early validation rejects the stack with "already
exists" (19 resources on a dev upgrade, 2026-11-11).

The id is therefore fixed at ``Neptune``; this test fails if it moves again.
"""

from __future__ import annotations

import json

import pytest

# Physical-name fragments of children that existed under the "Neptune" id on a
# live environment and collided when the id changed.
_NAMED_CHILDREN = (
    "graphsyncworker",
    "identityresolutionworker",
    "graph-sync-dlq-depth",
    "neptune-ncu-utilization",
    "neptune-buffer-cache-hit-ratio",
    "/neptune/writer-endpoint",
    "/neptune/read-endpoint",
    "/neptune/port",
    "/neptune/read-role-arn",
    "/neptune/write-role-arn",
    "/neptune/cluster-resource-id",
)

_NAME_KEYS = ("FunctionName", "Name", "AlarmName", "LogGroupName")


@pytest.fixture(scope="module")
def data_plane_template():
    from tests.stacks.test_data_plane_stack import _create_stack

    return _create_stack()


def test_the_named_children_keep_the_neptune_logical_ids(data_plane_template) -> None:
    resources = data_plane_template.to_json()["Resources"]

    def ids_named(fragment):
        return [
            lid
            for lid, r in resources.items()
            if fragment
            in json.dumps({k: v for k, v in (r.get("Properties") or {}).items() if k in _NAME_KEYS})
        ]

    for fragment in _NAMED_CHILDREN:
        found = ids_named(fragment)
        assert found, fragment
        assert all(
            lid.startswith("Neptune") and not lid.startswith("NeptuneAnalytics") for lid in found
        ), (fragment, found)


def test_the_cluster_keeps_its_logical_id_prefix(data_plane_template) -> None:
    resources = data_plane_template.to_json()["Resources"]
    clusters = [lid for lid, r in resources.items() if r["Type"] == "AWS::Neptune::DBCluster"]
    assert clusters
    assert all(lid.startswith("NeptuneCluster") for lid in clusters), clusters
