"""``GET /models/runtime/hub-catalog``: what the catalog list and install confirmation read."""

from __future__ import annotations

import pytest

from models.runtime.hub_catalog import import_entry

from .conftest import PLATFORM_ADMIN
from .test_hub_install import (
    REPO,
    _install,
    _passed_preflight,
    _preview,
    hub,  # noqa: F401 - the fixture
)

pytestmark = pytest.mark.usefixtures("hub")


def _catalog(invoke, permissions=None):
    return invoke("GET", "/models/runtime/hub-catalog", permissions=permissions or PLATFORM_ADMIN)


def test_lists_the_reviewed_entries_with_what_the_confirmation_shows(invoke) -> None:
    resp = _catalog(invoke, permissions="platform.models:read")
    assert resp["statusCode"] == 200, resp
    data = resp["body"]["data"]
    assert data["adminImportEnabled"] is False
    (flux,) = [i for i in data["items"] if i["repo"] == REPO]
    entry = import_entry(REPO)
    assert flux["revision"] == entry.revision and flux["trust"] == "tested"
    assert flux["profile"] == "diffusers-async" and flux["instanceType"] == "ml.g6e.xlarge"
    assert flux["license"] == entry.license and flux["task"] == "text-to-image"
    assert flux["sizeBytes"] == sum(f.size for f in entry.files) and flux["fileCount"] == 23
    assert flux.get("installation") is None  # absent until installed


def test_shows_the_installation_and_no_upgrade_at_the_pinned_commit(
    invoke, runtime_api, clock
) -> None:
    p = _passed_preflight(runtime_api, clock)
    pv = _preview(invoke, p.preflight_id)["body"]["data"]["previewId"]
    iid = _install(invoke, pv, p.preflight_id)["body"]["data"]["installationId"]
    (flux,) = [i for i in _catalog(invoke)["body"]["data"]["items"] if i["repo"] == REPO]
    assert flux["installation"]["installationId"] == iid
    assert flux["installation"]["version"] == import_entry(REPO).revision
    assert flux["installation"]["upgradeAvailable"] is False


def test_needs_platform_models_read(invoke) -> None:
    assert _catalog(invoke, permissions="models:read")["statusCode"] == 403


def test_each_entry_says_how_its_profile_runs(invoke) -> None:
    """The UI builds the placement member from ``serving``; a Lambda profile is not an endpoint."""
    items = {i["repo"]: i for i in _catalog(invoke)["body"]["data"]["items"]}
    flux = items[REPO]["serving"]
    assert flux == {
        "driver": "sagemaker-async",
        "imageKey": "sagemaker-serving-v1#amd64",
        "kind": "endpoint",
        "billing": "instance_hour",
    }
    swin = items["onnx-community/swin-tiny-patch4-window7-224-ONNX"]["serving"]
    assert swin["driver"] == "lambda-container" and swin["kind"] == "lambda"
    assert swin["imageKey"] == "lambda-runtime-v1#arm64"
    assert swin["billing"] == "invocation_duration" and swin["memoryMb"] == 3072


def test_an_instance_the_region_does_not_offer_is_replaced_by_one_it_does(invoke, offering) -> None:
    offering.unavailable = {"ml.g6e.xlarge"}
    (flux,) = [i for i in _catalog(invoke)["body"]["data"]["items"] if i["repo"] == REPO]
    assert flux["instanceType"] != "ml.g6e.xlarge"
    assert flux["instanceType"] in flux["instanceChoices"] and flux["instanceOffered"] is True


def test_the_fitted_instance_stays_when_it_is_offered(invoke) -> None:
    (flux,) = [i for i in _catalog(invoke)["body"]["data"]["items"] if i["repo"] == REPO]
    assert flux["instanceType"] == "ml.g6e.xlarge" and flux["instanceOffered"] is True
