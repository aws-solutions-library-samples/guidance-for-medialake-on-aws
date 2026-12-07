"""Parity: retry_taxonomy must agree with contracts/errors/error-classes.json.

The ASL generator's per-class retriers embed the contract's backoff values
(the deploy worker can't read the contracts tree at runtime). This test asserts
the embedded values match the JSON so the two never drift: same class set, same
retryability, and the same backoff numbers for the retryable classes.
"""

from __future__ import annotations

import json
from pathlib import Path

from domain.retry_taxonomy import NON_RETRYABLE_CLASSES, RETRYABLE_CLASSES

_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "errors" / "error-classes.json"


def _contract_by_name() -> dict[str, dict]:
    doc = json.loads(_CONTRACT.read_text(encoding="utf-8"))
    return {c["name"]: c for c in doc["classes"]}


def test_contract_file_exists():
    assert _CONTRACT.is_file(), f"missing contract: {_CONTRACT}"


def test_every_contract_class_is_represented():
    contract = _contract_by_name()
    represented = {rc.name for rc in (*RETRYABLE_CLASSES, *NON_RETRYABLE_CLASSES)}
    assert set(contract) == represented, (
        f"taxonomy/contract class set mismatch: "
        f"contract={sorted(contract)} taxonomy={sorted(represented)}"
    )


def test_retryability_matches_contract():
    contract = _contract_by_name()
    for rc in RETRYABLE_CLASSES:
        assert contract[rc.name]["retryable"] is True, f"{rc.name} should be retryable"
    for rc in NON_RETRYABLE_CLASSES:
        assert contract[rc.name]["retryable"] is False, f"{rc.name} should not be retryable"


def test_retryable_backoff_values_match_contract():
    contract = _contract_by_name()
    for rc in RETRYABLE_CLASSES:
        backoff = contract[rc.name]["backoff"]
        assert rc.interval_seconds == backoff["intervalSeconds"], rc.name
        assert rc.max_attempts == backoff["maxAttempts"], rc.name
        assert rc.backoff_rate == backoff["backoffRate"], rc.name
        assert rc.max_delay_seconds == backoff["maxDelaySeconds"], rc.name
