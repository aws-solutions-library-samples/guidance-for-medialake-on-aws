"""A failed adoption redeploy puts the pin back.

Adoption advances a pin and redeploys with nobody watching. When that redeploy
fails, the live state machine is still the previous definition, so the row must
not keep claiming the new version — otherwise the pipeline reads as running a
version it is not, and the next adoption event skips it as already advanced.

"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest


@pytest.fixture
def revert():
    from pipelines.workers.deploy_pipeline.handler import _revert_adopted_node_patch

    return _revert_adopted_node_patch


class _Repo:
    """Minimal repository seam: one pipeline, recorded writes."""

    def __init__(self, versions: dict[str, str]):
        self.nodes = [
            SimpleNamespace(instance_id=i, node_type="s3-copy", version=v)
            for i, v in versions.items()
        ]
        self.nodes.append(SimpleNamespace(instance_id="other", node_type="delay", version="1.0.0"))
        self.pipeline = SimpleNamespace(
            configuration=SimpleNamespace(nodes=self.nodes), current_version=2
        )
        self.updates = 0
        self.snapshots: list[dict] = []

    def get(self, tenant_id, pipeline_id):  # noqa: ARG002
        return self.pipeline

    def update(self, tenant_id, pipeline):  # noqa: ARG002
        self.updates += 1

    def create_version(self, *, tenant_id, pipeline_id, version, snapshot):  # noqa: ARG002
        self.snapshots.append(snapshot)


ADOPTION = {"node_type": "s3-copy", "from": "1.2.0", "to": "1.2.3"}


def test_every_instance_of_the_type_goes_back_and_the_revert_is_recorded(revert):
    repo = _Repo({"a": "1.2.3", "b": "1.2.3"})
    revert(repo, "t1", "p1", ADOPTION, "tier2: Invalid S3 URI scheme")

    assert [n.version for n in repo.nodes] == ["1.2.0", "1.2.0", "1.0.0"]  # delay untouched
    assert repo.updates == 1
    assert repo.pipeline.current_version == 3
    snap = repo.snapshots[-1]
    assert snap["trigger"] == "node_patch"
    assert snap["outcome"] == "reverted_deploy_failed"
    assert (snap["from"], snap["to"]) == ("1.2.3", "1.2.0")
    assert snap["instances"] == ["a", "b"]
    assert "Invalid S3 URI" in snap["reason"]
    json.dumps(snap)  # the snapshot must be serializable as written


def test_a_pipeline_that_never_advanced_is_left_alone(revert):
    repo = _Repo({"a": "1.2.0"})
    revert(repo, "t1", "p1", ADOPTION, "boom")
    assert repo.updates == 0 and repo.snapshots == []


def test_an_incomplete_adoption_payload_is_ignored(revert):
    repo = _Repo({"a": "1.2.3"})
    revert(repo, "t1", "p1", {"node_type": "s3-copy"}, "boom")
    revert(repo, "t1", "p1", {}, "boom")
    assert repo.updates == 0


def test_a_repository_failure_never_raises_from_the_failure_path(revert):
    class Broken(_Repo):
        def update(self, *a, **k):
            raise RuntimeError("ddb down")

    repo = Broken({"a": "1.2.3"})
    revert(repo, "t1", "p1", ADOPTION, "boom")  # must not raise
