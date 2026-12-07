"""Running a driver in a location from home (``drivers/remote.py``, task 8.1).

Home's ``RemoteDriver`` encodes each call, the agent-side ``run_request`` decodes it, runs the real
``sagemaker-async`` driver (here on the fake cloud) and encodes the result back.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from models.runtime.drivers.base import Observed
from models.runtime.drivers.remote import (
    METHODS,
    RemoteDriver,
    RemoteDriverError,
    decode,
    encode,
    run_request,
)
from models.runtime.drivers.sagemaker_async.results import SageMakerObserved
from models.runtime.errors import DriverError, ErrorCode

from .driver_conformance.sagemaker_async_harness import SageMakerAsyncHarness

H = SageMakerAsyncHarness()


def _pair(cloud=None):  # noqa: ANN001, ANN202
    cloud = cloud or H.new_cloud()
    location_driver = H.driver(cloud)
    seen: list[dict[str, Any]] = []

    def call(request: dict[str, Any]) -> dict[str, Any]:
        wire = json.loads(json.dumps(request))  # what crosses Lambda is JSON
        seen.append(wire)
        return json.loads(
            json.dumps(
                run_request(
                    wire,
                    location_id=H.location.location_id,
                    environ={},
                    driver_factory=lambda *_: location_driver,
                )
            )
        )

    remote = RemoteDriver(
        local=H.driver(H.new_cloud()), driver_version="1.0.0", location=H.location, call=call
    )
    return cloud, remote, seen


def test_install_and_observe_run_in_the_location_with_the_same_results() -> None:
    cloud, remote, seen = _pair()
    spec = H.spec()
    plan = remote.plan(spec, Observed(phase="absent"), H.location)
    result = remote.provision(plan)
    assert result.created, result
    observed = remote.observe(H.record(spec, plan))
    assert isinstance(observed, SageMakerObserved)
    # The location's own driver, given the same inputs, plans the same thing.
    direct = H.driver(H.new_cloud()).plan(spec, Observed(phase="absent"), H.location)
    assert direct == plan
    assert [r["method"] for r in seen] == ["plan", "provision", "observe"]
    assert all(r["driverId"] == "sagemaker-async" for r in seen)


def test_a_subclassed_observed_stays_one_through_plan() -> None:
    value = SageMakerObserved(phase="ready", present=["a"], policies_present=True)
    assert decode(json.loads(json.dumps(encode(value)))) == value
    assert type(decode(encode([value]))[0]) is SageMakerObserved


def test_a_driver_refusal_comes_back_as_the_same_error_code() -> None:
    _, remote, _ = _pair()
    other = H.location.model_copy(update={"location_id": "loc-elsewhere"})
    with pytest.raises(DriverError) as exc:
        remote.plan(H.spec(), Observed(phase="absent"), other)
    assert exc.value.code == ErrorCode.PLACEMENT_INVALID


def test_unknown_methods_and_types_are_refused() -> None:
    assert run_request({"method": "exec"}, location_id="x", environ={})["error"]["code"] == (
        "METHOD_NOT_ALLOWED"
    )
    bad = {"method": "observe", "args": {"deployment": {"type": "Popen", "json": "{}"}}}
    assert run_request(bad, location_id="x", environ={})["error"]["code"] == "INVALID_REQUEST"
    with pytest.raises(RemoteDriverError):
        encode(object())
    assert set(METHODS) >= {"plan", "provision", "observe", "delete", "drain"}


def test_an_unexpected_failure_is_reported_not_raised() -> None:
    def boom(*_: Any) -> Any:
        raise RuntimeError("SageMaker is unreachable")

    spec = H.spec()
    record = H.record(
        spec, H.driver(H.new_cloud()).plan(spec, Observed(phase="absent"), H.location)
    )
    req = {"method": "observe", "args": {"deployment": encode(record)}}
    out = run_request(req, location_id="x", environ={}, driver_factory=boom)
    assert out["error"]["code"] == "DRIVER_RAISED" and "unreachable" in out["error"]["message"]
    remote = RemoteDriver(
        local=H.driver(H.new_cloud()),
        driver_version="1.0.0",
        location=H.location,
        call=lambda _: out,
    )
    with pytest.raises(RemoteDriverError, match="DRIVER_RAISED"):
        remote.observe(record)


def test_the_runtime_layer_zip_is_deterministic_and_complete(tmp_path: Path) -> None:
    from models.runtime.infra.location_ports import runtime_layer_zip

    root = tmp_path / "runtime"
    (root / "drivers").mkdir(parents=True)
    (root / "__init__.py").write_text("")
    (root / "drivers" / "remote.py").write_text("X = 1\n")
    (root / "drivers" / "__pycache__").mkdir()
    (root / "drivers" / "__pycache__" / "remote.cpython-313.pyc").write_bytes(b"\0")
    first = runtime_layer_zip(root, ("yaml", "requests"))
    assert first == runtime_layer_zip(root, ("yaml", "requests"))
    names = zipfile.ZipFile(io.BytesIO(first)).namelist()
    assert "python/runtime/drivers/remote.py" in names
    assert not any("__pycache__" in n for n in names)
    assert any(n.startswith("python/shared_utilities/") for n in names)
    assert any(n.startswith("python/yaml/") for n in names)
    assert any(n.startswith("python/requests/") for n in names)


def test_the_runtime_layer_carries_homes_botocore() -> None:
    from models.runtime.infra.location_ports import RUNTIME_DEPENDENCIES

    assert {"boto3", "botocore", "s3transfer"} <= set(RUNTIME_DEPENDENCIES)


def test_the_dispatcher_runs_only_non_home_deployments_remotely() -> None:
    from models.runtime.drivers.base import Location
    from models.runtime.workers.deploy_model.dispatcher import Dispatcher

    home = Location(location_id="home", region="eu-west-1", resource_prefix="ml", environment="dev")
    local = H.driver(H.new_cloud())
    calls: list[str] = []

    class Remote:
        def location(self, location_id: str) -> Location:
            calls.append(f"location:{location_id}")
            return H.location

        def driver(self, location_id: str, driver, version: str):  # noqa: ANN001, ANN201
            calls.append(f"driver:{location_id}:{version}")
            return RemoteDriver(
                local=driver, driver_version=version, location=H.location, call=dict
            )

    d = Dispatcher(
        table=None,  # type: ignore[arg-type]
        resolve_driver=lambda i, v: ("entry", local),  # type: ignore[arg-type,return-value]
        location=home,
        audit=None,  # type: ignore[arg-type]
        metrics=None,  # type: ignore[arg-type]
        artifact_store=None,  # type: ignore[arg-type]
        clock=lambda: None,  # type: ignore[arg-type,return-value]
        remote=Remote(),
    )

    class Dep:
        driver_id, driver_version = "sagemaker-async", "1.0.0"

        def __init__(self, location_id: str) -> None:
            self.location_id = location_id

    assert d._driver_for(Dep("home"))[1] is local  # type: ignore[arg-type]
    assert d._location_of(Dep("home")) is home  # type: ignore[arg-type]
    assert isinstance(d._driver_for(Dep("loc-euc1"))[1], RemoteDriver)  # type: ignore[arg-type]
    assert d._location_of(Dep("loc-euc1")) == H.location  # type: ignore[arg-type]
    assert calls == ["driver:loc-euc1:1.0.0", "location:loc-euc1"]
    assert d.has_remote_drivers


def test_every_sagemaker_async_result_type_crosses_the_boundary() -> None:
    """Found live: an uninstall in loc-euw1-test drained, and its result type was missing."""
    import inspect

    from pydantic import BaseModel

    from models.runtime.drivers.remote import TYPES
    from models.runtime.drivers.sagemaker_async import results

    defined = {
        name
        for name, cls in inspect.getmembers(results, inspect.isclass)
        if issubclass(cls, BaseModel) and cls.__module__ == results.__name__
    }
    assert defined <= set(TYPES), defined - set(TYPES)


def test_drain_runs_remotely() -> None:
    _, remote, seen = _pair()
    spec = H.spec()
    plan = remote.plan(spec, Observed(phase="absent"), H.location)
    remote.provision(plan)
    drained = remote.drain(H.record(spec, plan))
    assert drained.drained and seen[-1]["method"] == "drain"
