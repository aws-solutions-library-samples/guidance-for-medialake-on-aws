"""Tokens never reach framework state or logs (C3 token handling)."""

from __future__ import annotations

import logging

from run_redactor import RunRedactor
from token_handling import take_forwarded_token


def test_no_token_in_logs_NFR4_1(caplog):
    redactor = RunRedactor()
    forwarded = {"userAccessToken": "eyJhbGciOi.user-token-body.sig", "locale": "fr"}

    token, cleaned = take_forwarded_token(forwarded, redactor=redactor)
    assert token == "eyJhbGciOi.user-token-body.sig"
    # The token is removed before any framework state is built.
    assert cleaned == {"locale": "fr"}
    assert "userAccessToken" in forwarded  # the caller's dict is not mutated

    logger = logging.getLogger("test.token")
    logger.addFilter(redactor.logging_filter())
    with caplog.at_level(logging.INFO, logger="test.token"):
        logger.info("calling context with %s", token)
        logger.info("Authorization: Bearer %s", token)
    assert "user-token-body" not in caplog.text
    assert "[REDACTED]" in caplog.text


def test_no_forwarded_token_is_none():
    token, cleaned = take_forwarded_token({"locale": "fr"}, redactor=RunRedactor())
    assert token is None and cleaned == {"locale": "fr"}
    assert take_forwarded_token(None, redactor=RunRedactor()) == (None, {})
