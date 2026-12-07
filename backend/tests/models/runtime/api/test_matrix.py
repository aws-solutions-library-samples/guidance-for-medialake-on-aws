"""The model × location matrix: live Deployments per Model and location, cost."""

from __future__ import annotations

from . import flows as f

BOTH = "platform.models:read,platform.locations:read"


def test_the_matrix_lists_each_live_deployment_with_its_cost(invoke, runtime_api, pricing) -> None:
    data = f.installed(invoke)
    pricing.rates["ml.g5.xlarge"] = 1.408
    got = invoke("GET", "/models/runtime/matrix", permissions=BOTH)
    assert got["statusCode"] == 200, got
    body = got["body"]["data"]
    assert "home" in {loc["locationId"] for loc in body["locations"]}
    (row,) = body["rows"]
    assert row["installationId"] == data["installationId"]
    (cell,) = row["cells"]
    assert cell["deploymentId"] == data["deploymentId"]
    assert cell["locationId"] == "home" and cell["driver"] == "sagemaker-async"
    assert cell["imageKey"] == f.SM_IMAGE and cell["status"] == "waiting_for_artifacts"
    rate = pricing.hourly_rate(cell["instanceType"])
    assert cell["runtimePerHourUsd"] == round(rate, 4)
    assert cell["oneInstanceMonthUsd"] == round(rate * 730, 2)
    # Nothing is built yet, so storage is unpriced (absent), and the location total says so.
    assert "storagePerMonthUsd" not in cell
    totals = body["locationTotals"]["home"]
    assert totals["oneInstanceMonthUsd"] == round(rate * 730, 2)
    assert totals.get("storagePerMonthUsd") is None
    # No physical name or ARN leaves through the matrix.
    assert "arn:" not in str(body)


def test_an_unpriced_instance_is_none_not_zero(invoke, runtime_api, pricing) -> None:
    f.installed(invoke)
    pricing.rates.clear()
    body = invoke("GET", "/models/runtime/matrix", permissions=BOTH)["body"]["data"]
    (cell,) = body["rows"][0]["cells"]
    assert "runtimePerHourUsd" not in cell and "oneInstanceMonthUsd" not in cell
    assert body["locationTotals"]["home"].get("oneInstanceMonthUsd") is None


def test_the_matrix_needs_both_read_scopes(invoke, runtime_api) -> None:
    f.installed(invoke)
    only_models = invoke("GET", "/models/runtime/matrix", permissions="platform.models:read")
    assert only_models["statusCode"] == 403
    only_locations = invoke("GET", "/models/runtime/matrix", permissions="platform.locations:read")
    assert only_locations["statusCode"] == 403


def test_a_built_version_prices_its_storage(invoke, runtime_api, image_sizes, pricing) -> None:
    """Bundle and image GB-month at the Deployment region's rates."""
    from models.runtime.infra.runtime_table import _marshal, to_item

    from .. import state_builders as b

    iid = f.installed(invoke)["installationId"]
    part = runtime_api.read_model(iid)
    built = b.artifact_set(iid, f.SM_IMAGE, v=part.model.desired_version)
    runtime_api.client.put_item(TableName=runtime_api.table_name, Item=_marshal(to_item(built)))
    image_sizes.sizes[built.images[f.SM_IMAGE].image_uri] = 4_000_000_000
    body = invoke("GET", "/models/runtime/matrix", permissions=BOTH)["body"]["data"]
    (cell,) = body["rows"][0]["cells"]
    bundle_gb = sum(x.size for x in built.bundle.files) / 1_000_000_000
    expected = round(bundle_gb * 0.023 + 4.0 * 0.10, 4)
    assert cell["storagePerMonthUsd"] == expected
    assert body["locationTotals"]["home"]["storagePerMonthUsd"] == expected
