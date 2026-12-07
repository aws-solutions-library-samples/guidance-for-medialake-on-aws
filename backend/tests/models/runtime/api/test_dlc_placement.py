"""A DLC ``uri`` image outside its region needs a resolved digest."""

from __future__ import annotations

import copy

import pytest
import yaml

from models.runtime.api import deps
from models.runtime.packages import DirectoryPackageCatalog
from models.runtime.state.enums import LocationStatus

from ..paths import MOSS_MANIFEST
from . import flows as f
from ._dlc_uris import PT, TEI
from .test_locations_create import BODY, _create, _satellite, config  # noqa: F401 - fixture

LOC = BODY["locationId"]  # its satellite is in eu-central-1


def _package(root, uri: str) -> None:  # noqa: ANN001
    doc = yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8"))
    doc = copy.deepcopy(doc)
    doc["metadata"]["model_id"] = "dlc-model"
    doc["metadata"]["version"] = "1.0.0"
    for image in doc["spec"]["images"]:
        image.pop("ref", None)
        image["uri"] = uri
    target = root / "dlc-model" / "1.0.0" / "manifest.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.fixture
def located(invoke, runtime_api, config, monkeypatch):  # noqa: ANN001, ANN201, F811
    _satellite(config)
    assert _create(invoke)["statusCode"] == 202
    loc = runtime_api.get_location(LOC)
    runtime_api.put_location(
        loc.model_copy(update={"status": LocationStatus.ENABLED}),
        expected_record_version=loc.record_version,
    )
    return runtime_api


@pytest.mark.parametrize(("uri", "refusal"), [(PT, None), (TEI, "DLC_DIGEST_UNRESOLVED")])
def test_a_satellite_member_needs_the_dlc_digest_in_its_region(
    invoke,
    located,
    monkeypatch,
    tmp_path,
    uri,
    refusal,  # noqa: ANN001
) -> None:
    _package(tmp_path, uri)
    catalog = DirectoryPackageCatalog(tmp_path, deps.registry())
    monkeypatch.setattr(deps, "packages", lambda: catalog)
    placement = {"strategy": "single", "members": [f.member(**{"locationId": LOC})]}
    body = f.install_preview_body(
        source=f.source(modelId="dlc-model", version="1.0.0"), placement=placement
    )
    p = f.create_preview(invoke, body)
    if refusal is None:
        assert p["status"] == "applicable", p
    else:
        assert p["refusal"]["code"] == refusal, p
