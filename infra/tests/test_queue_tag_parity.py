"""Parity between the CDK and runtime copies of the queue discovery tags.

Two populations of queues carry these tags. CDK-declared queues get them from
``ManagedQueue`` using ``PlatformObservability``; connector queues created at
provisioning time get them from ``shared_utilities.queue_tags``, because a Lambda
cannot import the CDK constants package.

The duplication is deliberate — see the module docstring on ``queue_tags`` — but a
silent divergence would be worse than either choice. If the CDK side renamed
``medialake:managed-queue`` and the runtime side did not, discovery would return
half the queues with no error anywhere: the read path would simply report fewer
queues than exist, which is indistinguishable from a quiet account. This test is
what turns that into a red build.

Follows the loader pattern from
``backend/tests/nodes/workers/seed_catalog/test_ssm_path_parity.py``.

"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from constants import PlatformObservability

# infra/tests/ -> infra/ -> repo root
_REPO_ROOT = Path(__file__).resolve().parents[2]
_RUNTIME_MODULE_PATH = (
    _REPO_ROOT / "layers" / "shared-utilities" / "python" / "shared_utilities" / "queue_tags.py"
)

#: Every attribute that must be identical on both sides. Names as well as values:
#: comparing values alone would let a rename drift, and the escalator reads these
#: by name.
SHARED_ATTRIBUTES = (
    "TAG_MANAGED",
    "TAG_ROLE",
    "TAG_ROLE_MAIN",
    "TAG_ROLE_DLQ",
    "TAG_DOMAIN",
    "TAG_REPLAY_TARGET",
    "TAG_DLQ_KIND",
    "DLQ_KIND_REDRIVE",
    "DLQ_KIND_LAMBDA_FAILURE",
    "DLQ_KIND_DELIVERY_FAILURE",
)


@pytest.fixture(scope="module")
def runtime_tags():
    """Load the layer module by absolute path.

    The layer is not on this environment's import path and must stay
    dependency-free for exactly this reason — if it grew a boto3 import, this
    fixture would need a layer environment and the parity check would rot.
    """
    assert _RUNTIME_MODULE_PATH.is_file(), (
        f"runtime tag module missing at {_RUNTIME_MODULE_PATH} — the CDK tag "
        "vocabulary cannot be parity-checked without it"
    )
    spec = importlib.util.spec_from_file_location(
        "medialake_runtime_queue_tags", _RUNTIME_MODULE_PATH
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["medialake_runtime_queue_tags"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("attribute", SHARED_ATTRIBUTES)
def test_tag_vocabulary_is_identical(runtime_tags, attribute):
    cdk_value = getattr(PlatformObservability, attribute)
    runtime_value = getattr(runtime_tags, attribute, None)
    assert runtime_value is not None, (
        f"{attribute} is defined in PlatformObservability but missing from "
        "shared_utilities.queue_tags — runtime-provisioned queues would not carry it"
    )
    assert runtime_value == cdk_value, (
        f"{attribute} has drifted: CDK says {cdk_value!r}, runtime says {runtime_value!r}. "
        "Queues tagged by one side would be invisible to a reader using the other."
    )


def test_runtime_module_adds_no_tag_keys_of_its_own(runtime_tags):
    """A runtime-only tag key would be applied but never read by the CDK-side tests,
    so it would look supported while doing nothing."""
    runtime_keys = {
        name
        for name in runtime_tags.__all__
        if name.startswith("TAG_") or name.startswith("DLQ_KIND_")
    }
    assert runtime_keys == set(SHARED_ATTRIBUTES)


def test_helpers_emit_only_vocabulary_keys(runtime_tags):
    """Whatever the helpers produce has to be a key the discovery reader knows."""
    known_keys = {
        PlatformObservability.TAG_MANAGED,
        PlatformObservability.TAG_ROLE,
        PlatformObservability.TAG_DOMAIN,
        PlatformObservability.TAG_REPLAY_TARGET,
        PlatformObservability.TAG_DLQ_KIND,
    }
    main = runtime_tags.main_queue_tags(domain="connectors")
    dlq = runtime_tags.dlq_tags(domain="connectors", replay_target="q")
    assert set(main) <= known_keys
    assert set(dlq) <= known_keys


def test_main_and_dlq_helpers_disagree_only_on_role_and_kind(runtime_tags):
    main = runtime_tags.main_queue_tags(domain="connectors")
    dlq = runtime_tags.dlq_tags(domain="connectors", replay_target="ml2-dev-conn-abc")
    assert main[PlatformObservability.TAG_ROLE] == PlatformObservability.TAG_ROLE_MAIN
    assert dlq[PlatformObservability.TAG_ROLE] == PlatformObservability.TAG_ROLE_DLQ
    assert PlatformObservability.TAG_DLQ_KIND not in main
    assert dlq[PlatformObservability.TAG_DLQ_KIND] == PlatformObservability.DLQ_KIND_REDRIVE


def test_a_dlq_with_no_partner_queue_records_no_replay_target(runtime_tags):
    """Absence of the tag is the signal — it is what tells the inbox to offer
    inspect and discard instead of replay."""
    dlq = runtime_tags.dlq_tags(domain="users", kind=PlatformObservability.DLQ_KIND_LAMBDA_FAILURE)
    assert PlatformObservability.TAG_REPLAY_TARGET not in dlq
