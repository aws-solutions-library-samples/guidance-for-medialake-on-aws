"""``sagemaker-serverless`` stays a ``future`` placeholder pinned to AWS's limits.

item 16. The registry declares what SageMaker Serverless Inference offers so the
capability policy can refuse it; this test pins those declarations to the documented values,
so a change on AWS's side is a deliberate registry edit, not drift.

Source: "Deploy models with Amazon SageMaker Serverless Inference",
https://docs.aws.amazon.com/sagemaker/latest/dg/serverless-endpoints.html, read 2026-11-17:

* memory 1024 to 6144 MB in 1 GB steps ("Memory size");
* 5 GB of ephemeral disk whatever the memory ("Memory size");
* container images up to 10 GB ("Container support");
* not supported: GPUs, private Docker registries, VPC configuration and network isolation
  ("Feature exclusions").
"""

from __future__ import annotations

from datetime import date

import pytest

from models.runtime.capability_policy import POLICY, PROFILE_CLASSES, check
from models.runtime.errors import CapabilityRefusedError

DOCUMENTED = {"memoryMB": 6144, "ephemeralGB": 5, "imageGB": 10}
TODAY = date(2026, 11, 17)


@pytest.fixture()
def serverless(real_registry):  # noqa: ANN001, ANN201
    (entry,) = real_registry.versions("sagemaker-serverless")
    return entry


def test_it_is_a_metadata_only_future_placeholder(serverless) -> None:  # noqa: ANN001
    assert serverless.acceptance == "future"
    assert serverless.version == "0.0.0"
    assert serverless.config_schema is None and serverless.control_adapter is None
    assert serverless.invocation_adapter is None and serverless.image_contracts == []


def test_its_declared_limits_are_the_documented_ones(serverless) -> None:  # noqa: ANN001
    caps = serverless.capabilities
    assert caps.storage == DOCUMENTED
    assert caps.accelerators == ["none"]  # no GPUs
    # No VPC configuration and no network isolation: the platform's network only.
    assert caps.network.modes == ["aws-managed"]
    assert caps.network.network_isolation is False
    assert caps.invocation.sync is True and caps.invocation.async_ is False


@pytest.mark.parametrize("profile", PROFILE_CLASSES)
def test_the_policy_refuses_it_for_every_profile_class(serverless, profile) -> None:  # noqa: ANN001
    with pytest.raises(CapabilityRefusedError) as exc:
        check(serverless, profile, today=TODAY)
    refused = set(exc.value.failed_requirements)
    # The network exclusions alone refuse it, whatever the artifact delivery becomes.
    assert {"network-isolated", "no-general-egress"} <= refused
    assert refused <= {r.id for r in POLICY[profile]}
