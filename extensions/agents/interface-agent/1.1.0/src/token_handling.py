"""The forwarded user token (C3 token handling).

The browser sends the user's access token as the Bearer token and a copy in
``forwardedProps.userAccessToken`` for C2's check. The runtime takes it out
before any framework state is built, registers it with the run's redactor, and
holds it only to send as ``X-ML-Forwarded-Token`` on the context fetch.
"""

from __future__ import annotations

from typing import Any

from run_redactor import RunRedactor

FORWARDED_TOKEN_FIELD = "userAccessToken"


def take_forwarded_token(
    forwarded_props: dict[str, Any] | None, *, redactor: RunRedactor
) -> tuple[str | None, dict[str, Any]]:
    """Answer ``(token, props without the token)``; the input is not changed."""
    props = dict(forwarded_props or {})
    token = props.pop(FORWARDED_TOKEN_FIELD, None) or None
    if token is not None:
        redactor.register(token)
    return token, props
