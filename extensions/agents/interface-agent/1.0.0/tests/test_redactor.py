"""The runtime side of the per-run redactor."""

from __future__ import annotations

import json

import pytest
from run_redactor import MASK, RunContentWriteRefused, RunRedactor


def test_runtime_side_redaction_T23():
    counted: list[tuple[str, dict]] = []
    redactor = RunRedactor(count=lambda name, dims: counted.append((name, dims)))
    redactor.register("gw-token-0123456789")
    redactor.register("abc")  # too short to register safely

    text = 'header gw-token-0123456789 and json "gw-token-0123456789"'
    assert "gw-token-0123456789" not in redactor.scrub(text)
    assert redactor.scrub("abc stays") == "abc stays"

    url = "https://bucket.s3.amazonaws.com/k?X-Amz-Credential=AKIA&X-Amz-Signature=deadbeef&x=1"
    stripped = redactor.scrub(url)
    assert "deadbeef" not in stripped and "AKIA" not in stripped and "x=1" in stripped

    event = {"payload": {"note": "used gw-token-0123456789", "n": 1}}
    assert json.dumps(redactor.scrub_json(event)).count(MASK) == 1

    # A run-store body that still carries the value is refused and counted.
    with pytest.raises(RunContentWriteRefused):
        redactor.assert_safe_to_store(b'{"leak": "gw-token-0123456789"}')
    assert counted == [("RunContentWriteRefused", {"Component": "runtime"})]
    redactor.assert_safe_to_store(b'{"clean": true}')
