"""``LambdaLocationQuotas``: the preview's synchronous read of a satellite's quotas."""

from __future__ import annotations

import io
import json
from typing import Any

from models.runtime.infra.worker_invoker import LambdaLocationQuotas

REPORT = [{"instanceType": "ml.g5.2xlarge", "offered": True, "ok": True}]


class _Lambda:
    def __init__(self, body: Any = None, fail: bool = False) -> None:
        self.body, self.fail, self.calls = body, fail, []

    def invoke(self, **kw: Any) -> dict[str, Any]:
        self.calls.append(kw)
        if self.fail:
            raise TimeoutError("read timeout")
        return {"Payload": io.BytesIO(json.dumps(self.body).encode())}


def test_it_asks_the_worker_synchronously_and_caches_answers() -> None:
    lam = _Lambda({"quotas": REPORT})
    q = LambdaLocationQuotas("m2-dev-modelctl-locations", client=lam)
    assert q.check("loc-a", ["ml.g5.2xlarge"]) == REPORT
    assert q.check("loc-a", ["ml.g5.2xlarge"]) == REPORT and len(lam.calls) == 1
    call = lam.calls[0]
    assert "InvocationType" not in call  # RequestResponse
    assert json.loads(call["Payload"]) == {
        "action": "quota-check",
        "locationId": "loc-a",
        "instanceTypes": ["ml.g5.2xlarge"],
    }


def test_a_failure_or_an_error_answer_is_unknown_and_not_cached() -> None:
    lam = _Lambda(fail=True)
    q = LambdaLocationQuotas("fn", client=lam)
    assert q.check("loc-a", ["ml.g5.2xlarge"]) is None
    assert q.check("loc-a", ["ml.g5.2xlarge"]) is None and len(lam.calls) == 2
    err = LambdaLocationQuotas("fn", client=_Lambda({"error": {"code": "NOT_FOUND"}}))
    assert err.check("loc-a", ["ml.g5.2xlarge"]) is None
