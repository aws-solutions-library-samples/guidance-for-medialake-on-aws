"""The prompt projection store, the prompts reader and the consumer."""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402
import pytest

DIGEST = "sha256:" + "a" * 64


def _published(event_id="e1", tenant="t-1", version=1):
    return {
        "detail-type": "PromptVersionPublished",
        "source": "media-lake.prompts",
        "detail": {
            "tenant_id": tenant,
            "event_id": event_id,
            "prompt_id": "pr-1",
            "version": version,
            "name": "Clip summary",
            "content_digest": DIGEST,
        },
    }


def test_the_projection_is_tenant_scoped_and_deduplicated(aws):
    from domain.prompt_projection import apply_event

    store = fr.PromptTemplateRefRepository()
    assert apply_event(store, _published()) is True
    assert apply_event(store, _published()) is False  # same event id
    assert apply_event(store, _published("e2", tenant="t-2")) is True
    assert store.get("t-1", "pr-1", 1).content_digest == DIGEST
    assert [r.tenant_id for r in store.list_for_tenant("t-2")] == ["t-2"]
    assert store.get("t-2", "pr-9", 1) is None
    apply_event(store, _published("e3", version=2))
    assert [r.version for r in store.for_prompt("t-1", "pr-1")] == [1, 2]


def test_the_consumer_folds_an_event(aws, monkeypatch):
    from unittest.mock import MagicMock

    from workers.prompt_projection import handler as worker

    context = MagicMock(function_name="prompt-projection", aws_request_id="r-1")
    monkeypatch.setattr(worker, "_store", None)
    assert worker.handler(_published("e7"), context) == {"changed": True}
    assert worker.handler(_published("e7"), context) == {"changed": False}


def test_the_consumer_reads_a_buffered_batch_and_reports_only_the_failure(aws, monkeypatch):
    """Through its BufferedSubscription: SQS Records whose
    bodies are the EventBridge events; a failed record is retried on its own."""
    import json
    from unittest.mock import MagicMock

    import domain.prompt_projection as projection
    from workers.prompt_projection import handler as worker

    context = MagicMock(function_name="prompt-projection", aws_request_id="r-2")
    monkeypatch.setattr(worker, "_store", None)
    real = projection.apply_event

    def flaky(store, event):
        if event["detail"].get("event_id") == "boom":
            raise RuntimeError("DynamoDB throttled")
        return real(store, event)

    monkeypatch.setattr(projection, "apply_event", flaky)
    bad = _published("boom")
    result = worker.handler(
        {
            "Records": [
                {"messageId": "m-1", "body": json.dumps(_published("e8"))},
                {"messageId": "m-2", "body": json.dumps(bad)},
                {"messageId": "m-3", "body": "not json"},
            ]
        },
        context,
    )
    assert result["batchItemFailures"] == [{"itemIdentifier": "m-2"}]
    assert result["changed"] == 1
    assert result["refused"] == 1
    assert fr.PromptTemplateRefRepository().get("t-1", "pr-1", 1) is not None


def test_prompts_reader_keeps_content_and_digest(monkeypatch):
    import infra.prompts_client as pc

    import shared_utilities.http_client as hc

    calls = []

    class _Resp:
        ok = True
        status_code = 200

        def json(self):
            return {
                "data": {
                    "promptId": "pr-1",
                    "version": 1,
                    "status": "published",
                    "publishedBy": "u-1",
                    "segments": [{"role": "system", "templateBody": "Summarise."}],
                    "contentDigest": DIGEST,
                }
            }

    monkeypatch.setattr(
        hc.HttpClient, "get", lambda self, path, **kw: (calls.append((path, kw)), _Resp())[1]
    )
    monkeypatch.setattr(hc.HttpClient, "close", lambda self: None)
    got = pc.PromptsClient("https://api.example.com/v1").read_version(
        tenant_id="t-1", prompt_id="pr-1", version=1
    )
    assert got == {
        "segments": [{"role": "system", "templateBody": "Summarise."}],
        "contentDigest": DIGEST,
    }
    (path, kw) = calls[0]
    assert path == "/prompts/pr-1/versions/1"
    assert kw["headers"]["X-Tenant-ID"] == "t-1" and "Authorization" in kw["headers"]


def test_prompts_reader_failure_is_retryable(monkeypatch):
    import infra.prompts_client as pc

    import shared_utilities.http_client as hc

    class _Resp:
        ok = False
        status_code = 403

    monkeypatch.setattr(hc.HttpClient, "get", lambda self, path, **kw: _Resp())
    monkeypatch.setattr(hc.HttpClient, "close", lambda self: None)
    with pytest.raises(pc.PromptReadFailed) as exc:
        pc.PromptsClient("https://api.example.com/v1").read_version(
            tenant_id="t-1", prompt_id="p", version=1
        )
    assert exc.value.http_status == 503
