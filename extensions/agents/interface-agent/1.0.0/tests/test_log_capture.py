"""Logs carry identifiers, digests, sizes and codes, never content."""

from __future__ import annotations

import logging

from log_capture import ContentFreeFilter, safe_fields


def test_no_content_in_logs_NFR4_2(caplog):
    prompt = "Please delete every clip from the Lyon match"
    fields = safe_fields(
        runId="run-1",
        toolRef="assets.delete",
        prompt=prompt,
        arguments={"assetIds": ["a1"]},
        result="deleted 3 assets",
        inputTokens=120,
    )
    assert fields["runId"] == "run-1" and fields["toolRef"] == "assets.delete"
    assert fields["inputTokens"] == 120
    for content_key in ("prompt", "arguments", "result"):
        assert content_key not in fields
        assert fields[f"{content_key}Digest"].startswith("sha256:")
        assert isinstance(fields[f"{content_key}Bytes"], int)

    logger = logging.getLogger("test.content")
    logger.addFilter(ContentFreeFilter())
    with caplog.at_level(logging.INFO, logger="test.content"):
        logger.info("turn", extra={"prompt": prompt, "runId": "run-1"})
    record = caplog.records[-1]
    assert not hasattr(record, "prompt")
    assert record.runId == "run-1"
    assert prompt not in caplog.text
