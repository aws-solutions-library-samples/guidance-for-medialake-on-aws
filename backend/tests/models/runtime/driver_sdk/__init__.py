"""The runtime driver SDK.

Everything a new runtime driver needs to prove itself against the conformance acceptance rules,
generalized from the first driver's conformance suite. It is test code: it lives under
``backend/tests`` so the runtime Lambda layer, which copies only ``backend/src/models/runtime``,
never ships it.

* :mod:`.fake_cloud`: :class:`FakeCloudBase`, the bookkeeping and failure injection every
  driver's fake cloud shares (crash before the n-th mutation, capacity, failed and stalled
  deletes, quota, a fake clock with a hang guard, the registry-before-create rule).
* :mod:`.harness`: :class:`ConformanceHarness`, the contract between a driver and the suite,
  with defaults for a :class:`FakeCloudBase`.
* :mod:`.checks`: :data:`CHECKS`, every property a driver must hold.
* :mod:`.runner`: :func:`run_conformance`, the report an acceptance record cites.
* :mod:`.table_support`: the moto runtime table the data-layer checks use.

``extensions/model-runtime-drivers/CONTRIBUTING.md`` walks through writing a driver with it.
"""

# Exports resolve on first use, so a fake cloud can import ``driver_sdk.fake_cloud`` without
# loading the checks (which import the test state builders, which import the fake driver).
_EXPORTS = {
    "CHECKS": ".checks",
    "Check": ".checks",
    "MAX_WAIT_SECONDS": ".fake_cloud",
    "FakeCloudBase": ".fake_cloud",
    "RegistryBeforeCreateViolation": ".fake_cloud",
    "SimulatedCrash": ".fake_cloud",
    "SimulatedHang": ".fake_cloud",
    "ARCHITECTURES": ".harness",
    "ConformanceFailure": ".harness",
    "ConformanceHarness": ".harness",
    "expect": ".harness",
    "guard": ".harness",
    "CheckResult": ".runner",
    "ConformanceReport": ".runner",
    "run_conformance": ".runner",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    return getattr(import_module(module, __name__), name)
