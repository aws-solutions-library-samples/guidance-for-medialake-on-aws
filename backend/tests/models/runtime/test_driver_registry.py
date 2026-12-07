"""Driver registry: loading, resolution and ranges, the install matrix, and dispatch."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from models.runtime import driver_registry as dr
from models.runtime.driver_registry import (
    ACCEPTANCE_STATES,
    DriverEntry,
    can_install,
    can_reference,
    load_registry,
    require_install,
)
from models.runtime.drivers.registry_dispatch import control_adapter_class, import_control_adapter
from models.runtime.drivers.sagemaker_async import SageMakerAsyncDriver
from models.runtime.errors import DriverError, ErrorCode, RegistryError
from models.runtime.semver import parse_range, parse_version

from .fake_local_driver import FakeLocalDriver
from .paths import REAL_REGISTRY, RUNTIME_SRC

_CAPS = {
    "invocation": {"sync": False, "async": True},
    "accelerators": ["none"],
    "network": {"modes": ["vpc-isolated-s3-only"], "networkIsolation": False},
}
_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "properties": {"n": {"type": "integer"}},
}


def _entry(acceptance: str, *, driver_id: str = "d", version: str = "1.0.0", **extra: Any) -> dict:
    data: dict[str, Any] = {"id": driver_id, "version": version, "acceptance": acceptance}
    data["capabilities"] = _CAPS
    if acceptance != "future":
        data["config_schema"] = f"{driver_id}/{parse_version(version)[0]}.schema.json"
        data["image_contracts"] = [{"contract": "c-v1", "architectures": ["amd64"]}]
    if acceptance in ("experimental", "accepted"):
        data["control_adapter"] = ".drivers.sagemaker_async:SageMakerAsyncDriver"
    data.update(extra)
    return data


def _write_registry(tmp_path: Path, entries: list[dict]) -> Path:
    path = tmp_path / "registry.yaml"
    path.write_text(
        yaml.safe_dump({"api_version": dr.REGISTRY_API_VERSION, "drivers": entries}),
        encoding="utf-8",
    )
    for e in entries:
        if e.get("config_schema"):
            schema = tmp_path / e["config_schema"]
            schema.parent.mkdir(parents=True, exist_ok=True)
            schema.write_text(json.dumps(_SCHEMA), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Semver subset
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rng", "inside", "outside"),
    [
        (">=1.0.0 <2.0.0", ["1.0.0", "1.9.9"], ["0.9.9", "2.0.0"]),
        ("1.2.3", ["1.2.3"], ["1.2.4", "1.2.2"]),
        ("=1.2.3", ["1.2.3"], ["1.2.4"]),
        (">1.0.0", ["1.0.1", "9.0.0"], ["1.0.0"]),
        ("<=1.4.3", ["1.4.3", "0.0.1"], ["1.4.4"]),
    ],
)
def test_range_membership(rng, inside, outside) -> None:
    r = parse_range(rng)
    assert all(r.contains(v) for v in inside)
    assert not any(r.contains(v) for v in outside)


@pytest.mark.parametrize(
    "rng", ["", "^1.0.0", "~1.0.0", "1.0", ">=1.0.0-rc1", "1.0.0 >=1.0.0", "v1.0.0"]
)
def test_unsupported_range_syntax_is_refused(rng) -> None:
    with pytest.raises(ValueError):
        parse_range(rng)


# ---------------------------------------------------------------------------
# Loading and the production registry
# ---------------------------------------------------------------------------


def test_default_path_is_the_repository_registry() -> None:
    assert dr.default_registry_path() == REAL_REGISTRY


def test_no_bundled_registry_copy_is_checked_in() -> None:
    # A bundle build writes runtime/_registry/; a committed copy would shadow the source.
    assert not (RUNTIME_SRC / "_registry").exists()


def test_production_registry_states(real_registry) -> None:
    states = {e.id: e.acceptance for e in real_registry.entries}
    assert states == {
        "sagemaker-async": "accepted",
        "lambda-container": "accepted",
        "sagemaker-serverless": "future",
    }


@pytest.mark.parametrize(
    "entry",
    [
        _entry("future", config_schema="d/0.schema.json"),
        _entry("future", control_adapter=".x:Y"),
        _entry("future", image_contracts=[{"contract": "c-v1", "architectures": ["amd64"]}]),
        {k: v for k, v in _entry("planned").items() if k != "config_schema"},
        {k: v for k, v in _entry("planned").items() if k != "image_contracts"},
        _entry("planned", config_schema="d/2.schema.json"),
        {k: v for k, v in _entry("experimental").items() if k != "control_adapter"},
        _entry("accepted", control_adapter="not a path"),
        _entry("planned", surprise=True),
        {**_entry("planned"), "version": "1.0"},
        {k: v for k, v in _entry("planned").items() if k != "capabilities"},
    ],
    ids=[
        "future-with-schema",
        "future-with-adapter",
        "future-with-contracts",
        "planned-no-schema",
        "planned-no-contracts",
        "schema-major-mismatch",
        "experimental-no-adapter",
        "bad-adapter-path",
        "unknown-key",
        "bad-version",
        "no-capabilities",
    ],
)
def test_malformed_registry_entries_are_refused(tmp_path, entry) -> None:
    with pytest.raises(RegistryError) as exc:
        load_registry(_write_registry(tmp_path, [entry]))
    assert exc.value.code is ErrorCode.REGISTRY_INVALID


def test_duplicate_driver_version_is_refused(tmp_path) -> None:
    with pytest.raises(RegistryError):
        load_registry(_write_registry(tmp_path, [_entry("planned"), _entry("planned")]))


def test_invalid_config_schema_is_refused(tmp_path) -> None:
    path = _write_registry(tmp_path, [_entry("planned")])
    (tmp_path / "d" / "1.schema.json").write_text(json.dumps({"type": "nonsense"}))
    registry = load_registry(path)
    with pytest.raises(RegistryError):
        registry.config_schema(registry.entries[0])


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------


@pytest.fixture()
def multi(tmp_path):
    return load_registry(
        _write_registry(
            tmp_path,
            [
                _entry("accepted", version="1.0.0"),
                _entry("accepted", version="1.2.0"),
                _entry("planned", version="1.10.1"),
                _entry("planned", version="2.0.0"),
            ],
        )
    )


@pytest.mark.parametrize(
    ("rng", "expected"),
    [
        (">=1.0.0 <2.0.0", "1.10.1"),  # numeric, not lexical, ordering
        (">=1.0.0 <1.10.0", "1.2.0"),
        ("1.0.0", "1.0.0"),
        (">=1.0.0", "2.0.0"),
    ],
)
def test_resolve_picks_the_highest_version_in_range(multi, rng, expected) -> None:
    assert multi.resolve("d", rng).version == expected


def test_resolve_unknown_driver(multi) -> None:
    with pytest.raises(DriverError) as exc:
        multi.resolve("nope", "1.0.0")
    assert exc.value.code is ErrorCode.DRIVER_UNKNOWN


@pytest.mark.parametrize("rng", [">=3.0.0", "1.1.0", "bad"])
def test_resolve_unsatisfied_range(multi, rng) -> None:
    with pytest.raises(DriverError) as exc:
        multi.resolve("d", rng)
    assert exc.value.code is ErrorCode.DRIVER_VERSION_UNSATISFIED


# ---------------------------------------------------------------------------
# Acceptance: reference and the install matrix
# ---------------------------------------------------------------------------


def _model(acceptance: str) -> DriverEntry:
    return DriverEntry.model_validate(_entry(acceptance))


@pytest.mark.parametrize("acceptance", ACCEPTANCE_STATES)
def test_reference_is_allowed_from_planned_on(acceptance) -> None:
    assert can_reference(_model(acceptance)) is (acceptance != "future")


#: environment → nonprod. Production names compare case-insensitively.
_ENVS = {"prod": False, "PRODUCTION": False, " Prod ": False, "dev": True, "m2-dev": True}


def _installable(acceptance: str, nonprod: bool, flagged: bool) -> bool:
    return acceptance == "accepted" or (acceptance == "experimental" and nonprod and flagged)


@pytest.mark.parametrize("flagged", [True, False], ids=["flagged", "not-flagged"])
@pytest.mark.parametrize("environment", sorted(_ENVS))
@pytest.mark.parametrize("acceptance", ACCEPTANCE_STATES)
def test_install_matrix(acceptance, environment, flagged) -> None:
    entry = _model(acceptance)
    flags = ("d",) if flagged else ("some-other-driver",)
    expected = _installable(acceptance, _ENVS[environment], flagged)
    assert can_install(entry, environment, flags) is expected
    if expected:
        require_install(entry, environment, flags)
    else:
        with pytest.raises(DriverError) as exc:
            require_install(entry, environment, flags)
        assert exc.value.code is ErrorCode.DRIVER_NOT_ACCEPTED


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------


def test_dispatch_yields_the_sagemaker_async_driver_only_when_installable(real_registry) -> None:
    entry, cls = control_adapter_class(
        real_registry,
        "sagemaker-async",
        ">=1.0.0 <2.0.0",
        environment="dev",
        experimental_drivers=("sagemaker-async",),
    )
    assert cls is SageMakerAsyncDriver and entry.version == "1.0.0"
    # replaced the stub: constructing it touches nothing (settings, clients and
    # the resource registry are built lazily) and no operation is NotImplemented.
    driver = cls()
    assert driver.driver_id == "sagemaker-async"
    assert not getattr(cls, "__abstractmethods__", None)


@pytest.mark.parametrize(
    ("driver", "rng", "env", "flags", "code"),
    [
        (
            "sagemaker-serverless",
            "0.0.0",
            "dev",
            ("sagemaker-serverless",),
            ErrorCode.DRIVER_NOT_ACCEPTED,
        ),
        ("fake-local", "1.0.0", "dev", (), ErrorCode.DRIVER_UNKNOWN),
    ],
)
def test_dispatch_refuses(real_registry, driver, rng, env, flags, code) -> None:
    with pytest.raises(DriverError) as exc:
        control_adapter_class(
            real_registry, driver, rng, environment=env, experimental_drivers=flags
        )
    assert exc.value.code is code


@pytest.mark.parametrize("env", ["dev", "prod", "Production"])
def test_lambda_container_dispatches_unflagged_in_every_environment(real_registry, env) -> None:
    """Accepted at a gate review: no flag, and production names included."""
    from models.runtime.drivers.lambda_container import LambdaContainerDriver

    entry, cls = control_adapter_class(
        real_registry, "lambda-container", "1.0.0", environment=env, experimental_drivers=()
    )
    assert cls is LambdaContainerDriver and entry.acceptance == "accepted"
    assert not getattr(cls, "__abstractmethods__", None)
    assert cls().driver_id == "lambda-container"  # constructing it touches nothing


def test_the_accepted_sagemaker_async_needs_no_flag_in_any_environment(real_registry) -> None:
    for env in ("dev", "prod"):
        _, cls = control_adapter_class(real_registry, "sagemaker-async", "1.0.0", environment=env)
        assert cls is SageMakerAsyncDriver


@pytest.mark.parametrize(
    ("env", "flags"), [("prod", ("sagemaker-async",)), ("dev", ())], ids=["prod", "dev-no-flag"]
)
def test_an_experimental_driver_is_refused_outside_flagged_nonprod(
    experimental_registry, env, flags
) -> None:
    with pytest.raises(DriverError) as exc:
        control_adapter_class(
            experimental_registry,
            "sagemaker-async",
            "1.0.0",
            environment=env,
            experimental_drivers=flags,
        )
    assert exc.value.code is ErrorCode.DRIVER_NOT_ACCEPTED


def test_dispatch_resolves_the_fake_driver_from_the_test_registry(test_registry) -> None:
    _, cls = control_adapter_class(test_registry, "fake-local", "1.0.0", environment="prod")
    assert cls is FakeLocalDriver


def test_control_adapter_must_match_the_driver_id(tmp_path) -> None:
    registry = load_registry(_write_registry(tmp_path, [_entry("accepted", driver_id="other")]))
    with pytest.raises(RegistryError):
        import_control_adapter(registry.entries[0])
