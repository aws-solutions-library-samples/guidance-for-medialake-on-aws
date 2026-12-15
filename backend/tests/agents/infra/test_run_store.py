"""RunStore adapter tests: inline/reference, presign, redactor, tombstone."""

from __future__ import annotations

import infra.run_store as rs  # noqa: E402
import pytest


def test_inline_under_64kb(aws):
    store = rs.RunStore(s3_client=aws["s3"])
    small = b"x" * 100
    ref = store.put_body(tenant_id="t-1", run_id="run-1", body=small)
    assert ref["inline"] is True
    assert ref["ref"] is None
    assert ref["sizeBytes"] == 100
    assert ref["digest"].startswith("sha256:")
    assert store.classify(small) == "inline"


def test_over_64kb_is_a_reference_under_run_prefix(aws):
    store = rs.RunStore(s3_client=aws["s3"])
    big = b"y" * (rs.MAX_INLINE_BYTES + 1)
    ref = store.put_body(tenant_id="t-1", run_id="run-1", body=big)
    assert ref["ref"].startswith("agent-runs/t-1/run-1/")
    assert store.classify(big) == "reference"
    # The body is actually stored and reads back.
    assert store.get_body(ref["ref"]) == big


def test_model_call_key_layout_T20():
    k = rs.RunStore.model_call_key("t-1", "run-1", 3, "request")
    assert k == "agent-runs/t-1/run-1/model-calls/3/request.json"
    k2 = rs.RunStore.tool_call_key("t-1", "run-1", "tc-9", "result")
    assert k2 == "agent-runs/t-1/run-1/tool-calls/tc-9/result.json"
    with pytest.raises(ValueError):
        rs.RunStore.model_call_key("t-1", "run-1", 3, "bogus")


def test_presign_300s(aws):
    """The presigned GET lifetime is fixed at 300 s.

    moto signs SigV2-style (``Expires=<epoch>``), so we assert the adapter
    passes ``ExpiresIn=300`` to S3 rather than parsing moto's URL shape.
    """
    captured: dict = {}

    class _SpyS3:
        def generate_presigned_url(self, op, *, Params, ExpiresIn):  # noqa: N803
            captured["op"] = op
            captured["expires_in"] = ExpiresIn
            captured["params"] = Params
            return "https://signed"

    store = rs.RunStore(bucket="test-agent-runs", s3_client=_SpyS3())
    url = store.presign_get("agent-runs/t-1/run-1/payloads/x.json")
    assert url == "https://signed"
    assert captured["op"] == "get_object"
    assert captured["expires_in"] == 300
    assert captured["params"] == {
        "Bucket": "test-agent-runs",
        "Key": "agent-runs/t-1/run-1/payloads/x.json",
    }
    assert rs.PRESIGN_TTL_SECONDS == 300


def test_refuse_and_count_registered_value(aws):
    """The injected redactor refuse-and-count runs before every write."""
    calls: list[dict] = []

    def refuse_and_count(*, body, tenant_id, run_id):
        calls.append({"tenant_id": tenant_id, "run_id": run_id, "size": len(body)})
        return body  # allow

    store = rs.RunStore(s3_client=aws["s3"], refuse_and_count=refuse_and_count)
    body = b"q" * (rs.MAX_INLINE_BYTES + 1)
    store.store_model_call(tenant_id="t-1", run_id="run-1", sequence=0, part="request", body=body)
    assert calls == [{"tenant_id": "t-1", "run_id": "run-1", "size": len(body)}]


def test_refuse_and_count_refusal_blocks_write(aws):
    def refuse_and_count(*, body, tenant_id, run_id):
        raise RuntimeError("redacted-and-refused")

    store = rs.RunStore(s3_client=aws["s3"], refuse_and_count=refuse_and_count)
    body = b"q" * (rs.MAX_INLINE_BYTES + 1)
    key = rs.RunStore.model_call_key("t-1", "run-1", 0, "request")
    with pytest.raises(RuntimeError, match="redacted-and-refused"):
        store.store_model_call(
            tenant_id="t-1", run_id="run-1", sequence=0, part="request", body=body
        )
    # nothing was written
    import botocore.exceptions

    with pytest.raises(botocore.exceptions.ClientError):
        aws["s3"].get_object(Bucket="test-agent-runs", Key=key)


def test_record_run_content_flag_T4(aws, monkeypatch):
    """RECORD_RUN_CONTENT is read at call time: off -> no recording write."""
    store = rs.RunStore(s3_client=aws["s3"])
    monkeypatch.setenv("RECORD_RUN_CONTENT", "false")
    out = store.store_model_call(
        tenant_id="t-1", run_id="run-1", sequence=0, part="response", body=b"a" * 10
    )
    assert out["recorded"] is False
    assert out["ref"] is None
    # Flip it on: now it records.
    monkeypatch.setenv("RECORD_RUN_CONTENT", "true")
    out2 = store.store_model_call(
        tenant_id="t-1", run_id="run-1", sequence=1, part="response", body=b"a" * 10
    )
    assert out2["recorded"] is True
    assert out2["ref"] == "agent-runs/t-1/run-1/model-calls/1/response.json"
