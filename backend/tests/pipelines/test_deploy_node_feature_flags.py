"""The deploy worker must hand its feature flags to the node Lambdas it provisions.

A node reads its flag straight out of ``os.environ`` and treats absent as off. So a flag
the worker does not forward is indistinguishable, inside the node, from a flag an operator
turned off — and until this was fixed the worker forwarded none of them.

On a deployment with ``faces.celebrity_naming_enabled`` true in its config:
``face-name`` grouped 195 clusters and named zero, reporting
``celebrity_naming_enabled: False``. The same gap made ``face-suggest`` emit no candidates
and ``face-resolve`` raise at entry, so three pipelines were broken by one missing
propagation and two of them failed silently — the pipeline "succeeded" with a
feature quietly switched off.

The parity test below is the one that matters: it reads the flag names out of the node
sources themselves, so a node that starts reading a new flag fails here instead of
shipping a silently-disabled feature.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from ._deploy_env import set_deploy_env_vars

REPO_ROOT = Path(__file__).resolve().parents[3]
NODES_DIR = REPO_ROOT / "extensions" / "nodes"

#: Flag names look like this in node source: a bare string literal assigned to an
#: ``ENV_*`` constant or passed to ``os.environ.get``.
FLAG_LITERAL = re.compile(r'"((?:FACES|SHOTS|ONNX)_[A-Z0-9_]+)"')

#: Literals that match FLAG_LITERAL and are not flags: the 409 error codes the Entity
#: Service returns when the tenant's face switch refuses a write (person faces). A node
#: compares a response code against them; it never reads them from ``os.environ``.
NOT_FLAGS = frozenset({"FACES_OFF", "FACES_NOT_PERSISTENT"})


def _handler() -> object:
    set_deploy_env_vars()
    from pipelines.workers.deploy_pipeline import handler as mod

    return mod


def _flags_read_by_nodes() -> set[str]:
    """Every deployment flag name that appears in a pipeline node's source."""
    found: set[str] = set()
    for source in NODES_DIR.glob("*/*/src/*.py"):
        found.update(FLAG_LITERAL.findall(source.read_text(encoding="utf-8")))
    return found - NOT_FLAGS


class TestEveryFlagANodeReadsIsForwarded:
    def test_the_nodes_directory_was_actually_found(self):
        """Guards the parity test below from passing because it scanned nothing."""
        assert NODES_DIR.is_dir(), NODES_DIR
        assert list(NODES_DIR.glob("*/*/src/*.py"))

    def test_at_least_one_node_reads_a_flag(self):
        assert _flags_read_by_nodes()

    def test_no_node_reads_a_flag_the_worker_does_not_forward(self):
        """The regression. `face-name` read FACES_CELEBRITY_NAMING_ENABLED and the worker
        sent no flags at all, so the node saw it absent and skipped naming entirely."""
        mod = _handler()
        missing = _flags_read_by_nodes() - set(mod.NODE_FEATURE_FLAGS)
        assert not missing, (
            "these flags are read by a pipeline node but never injected into node "
            f"Lambdas, so the node will always see them off: {sorted(missing)}"
        )


class TestForwarding:
    @pytest.fixture(autouse=True)
    def _clear(self, monkeypatch):
        mod = _handler()
        for name in mod.NODE_FEATURE_FLAGS:
            monkeypatch.delenv(name, raising=False)

    def test_a_true_flag_reaches_the_node_env(self, monkeypatch):
        mod = _handler()
        monkeypatch.setenv("FACES_CELEBRITY_NAMING_ENABLED", "true")
        assert mod._node_service_env()["FACES_CELEBRITY_NAMING_ENABLED"] == "true"

    def test_a_false_flag_is_forwarded_rather_than_omitted(self, monkeypatch):
        """`"false"` survives the non-empty filter on purpose. A node's env then states
        the deployment's position instead of leaving it inferred from absence — which is
        the ambiguity that hid this bug."""
        mod = _handler()
        monkeypatch.setenv("FACES_SUGGESTION_ENABLED", "false")
        assert mod._node_service_env()["FACES_SUGGESTION_ENABLED"] == "false"

    def test_an_unset_flag_is_not_injected_as_an_empty_string(self, monkeypatch):
        """An empty string would shadow a node-side default with something that reads as
        neither on nor off."""
        mod = _handler()
        env = mod._node_service_env()
        assert "FACES_UNATTENDED_IDENTITIES" not in env
        assert "" not in env.values()

    def test_all_flags_are_forwarded_together(self, monkeypatch):
        mod = _handler()
        for name in mod.NODE_FEATURE_FLAGS:
            monkeypatch.setenv(name, "true")
        env = mod._node_service_env()
        assert {name: env.get(name) for name in mod.NODE_FEATURE_FLAGS} == dict.fromkeys(
            mod.NODE_FEATURE_FLAGS, "true"
        )

    def test_forwarding_does_not_disturb_the_service_urls(self, monkeypatch):
        """The flags are additive: a node that lost ASSET_SERVICE_URL fails with
        "requires an asset_service_url", which is the failure this env exists to avoid."""
        mod = _handler()
        monkeypatch.setenv("FACES_ENABLED", "true")
        env = mod._node_service_env()
        assert env["RESOURCE_PREFIX"] == os.environ["RESOURCE_PREFIX"]
        assert env["ENVIRONMENT"] == os.environ["ENVIRONMENT"]
        assert env["PIPELINE_DATA_BUCKET"]


class TestMediaConvertQueueForwarding:
    """mediaconvert-submit 2.4.0 reads MEDIACONVERT_QUEUE_ARN; the deploy worker forwards it."""

    def test_queue_arn_reaches_the_node_env_when_set(self, monkeypatch):
        mod = _handler()
        monkeypatch.setattr(mod, "MEDIACONVERT_QUEUE_ARN", "arn:aws:mediaconvert:r:1:queues/p")
        assert (
            mod._node_service_env()["MEDIACONVERT_QUEUE_ARN"] == "arn:aws:mediaconvert:r:1:queues/p"
        )

    def test_an_unset_queue_is_not_injected(self, monkeypatch):
        """No queue → the node falls back to the account default queue, as 2.3.x did."""
        mod = _handler()
        monkeypatch.setattr(mod, "MEDIACONVERT_QUEUE_ARN", "")
        assert "MEDIACONVERT_QUEUE_ARN" not in mod._node_service_env()
