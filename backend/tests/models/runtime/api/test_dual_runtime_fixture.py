"""The dual-runtime test fixture installs active-active on two drivers in home.

A live gate run installs it; this proves the API accepts it
and writes one ArtifactSet with both image keys and one Deployment per driver.
"""

from __future__ import annotations

import shutil

import pytest

from models.runtime.api import deps
from models.runtime.packages import DirectoryPackageCatalog
from models.runtime.state.entities import LocationDriver

from .. import state_builders as b
from ..paths import REPO_ROOT
from . import flows as f

FIXTURE = "test-dual-runtime-echo"
SM = {"driver": "sagemaker-async", "imageKey": "sagemaker-serving-v1#amd64"}
LC = {"driver": "lambda-container", "imageKey": "lambda-runtime-v1#arm64"}


@pytest.fixture
def with_fixture(runtime_api, package_root, monkeypatch, tmp_path):  # noqa: ANN001, ANN201
    root = tmp_path / "packages"
    shutil.copytree(package_root, root)
    shutil.copytree(REPO_ROOT / "extensions" / "models" / FIXTURE, root / FIXTURE)
    catalog = DirectoryPackageCatalog(root, deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    drivers = [
        LocationDriver(id="sagemaker-async", version_range=">=1 <2"),
        LocationDriver(id="lambda-container", version_range=">=1 <2"),
    ]
    runtime_api.put_location(b.home(drivers=drivers), expected_record_version=1)
    return runtime_api


def test_active_active_on_two_drivers_in_home(invoke, with_fixture, worker, builds) -> None:  # noqa: ANN001
    placement = {
        "strategy": "active-active",
        "members": [f.member(**SM), f.member(**LC)],
    }
    body = f.install_preview_body(
        source=f.source(modelId=FIXTURE, version="1.0.0"), placement=placement
    )
    p = f.create_preview(invoke, body)
    assert p["status"] == "applicable", p
    resp = f.install(
        invoke, preview_id=p["previewId"], source=f.source(modelId=FIXTURE, version="1.0.0")
    )
    assert resp["statusCode"] == 202, resp
    part = with_fixture.read_model(resp["body"]["data"]["installationId"])
    assert sorted(d.driver_id for d in part.deployments) == ["lambda-container", "sagemaker-async"]
    assert {d.location_id for d in part.deployments} == {"home"}
    (artifact_set,) = part.artifact_sets
    assert sorted(artifact_set.images) == [LC["imageKey"], SM["imageKey"]]
    assert part.model.provider_model_id == FIXTURE
    (rollout,) = part.rollouts
    assert [w.members for w in rollout.waves] == [["home"]]
