"""The connectors-side hash-outcome vocabulary must match the assets-side one.

The compute worker lives in **connectors** and the state machine it reports into
lives in **assets**. Separate Lambda deployment packages, so neither can import the
other — the same constraint that makes ``schema/infra/constants.py`` duplicate the
CDK resolver-route map.

Duplication without a parity check is drift with extra steps. A worker reporting
``crt_unavailable`` into a consumer that only knows ``crc_unavailable`` writes an
unrecognised string rather than raising, so the asset lands in a state nothing can
interpret and no test notices.

Read by **file path** rather than imported, because importing ``assets.domain`` from
a ``connectors`` test would put two packages' top-level ``domain`` on one
``sys.path`` — which is the collision ``scripts/ci/backend-domain-tests.sh`` exists
to prevent.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
from domain.hash_outcomes import HashFailureReason, HashState

_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"


@pytest.fixture(scope="module")
def assets_module():
    path = _BACKEND_SRC / "assets" / "domain" / "content_hash.py"
    name = "_assets_content_hash_for_parity"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader, path
    module = importlib.util.module_from_spec(spec)
    # Registered BEFORE exec: creating a `StrEnum` reads
    # `sys.modules[cls.__module__].__dict__`, so an unregistered module raises
    # `AttributeError: 'NoneType' object has no attribute '__dict__'` at class
    # definition rather than anywhere near the cause.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_the_hash_states_match_exactly(assets_module) -> None:
    assert {member.value for member in HashState} == {
        member.value for member in assets_module.HashState
    }


def test_the_failure_reasons_match_exactly(assets_module) -> None:
    assert {member.value for member in HashFailureReason} == {
        member.value for member in assets_module.HashFailureReason
    }


def test_the_member_NAMES_match_too_not_just_the_values(assets_module) -> None:
    """A renamed member with an unchanged value still breaks every call site."""
    assert {m.name for m in HashState} == {m.name for m in assets_module.HashState}
    assert {m.name for m in HashFailureReason} == {m.name for m in assets_module.HashFailureReason}


def test_the_connectors_copy_carries_only_the_vocabulary(assets_module) -> None:
    """Narrow duplication on purpose: the worker emits states, it does not adjudicate.

    Copying the adjudication or the classification sets would give two
    implementations of one decision, and the copy is the one nobody updates.
    """
    import domain.hash_outcomes as connectors_module

    assert set(connectors_module.__all__) == {"HashFailureReason", "HashState"}
    for adjudication in ("adjudicate_late_claim", "PERMANENT_REASONS", "hashes_match"):
        assert not hasattr(connectors_module, adjudication)
        assert hasattr(assets_module, adjudication)


def test_the_worker_reports_reasons_from_the_shared_vocabulary() -> None:
    """Asserted on source: a literal string would bypass the parity check entirely."""
    worker = (
        _BACKEND_SRC / "connectors" / "workers" / "checksum_compute" / "handler.py"
    ).read_text(encoding="utf-8")
    assert "from domain.hash_outcomes import" in worker
    assert "HashFailureReason.CRT_UNAVAILABLE.value" in worker
    assert "HashFailureReason.CONSUMER_URL_UNCONFIGURED.value" in worker
    assert "HashFailureReason.ATTACH_REJECTED.value" in worker
    assert '"reason": "crc_unavailable"' not in worker
