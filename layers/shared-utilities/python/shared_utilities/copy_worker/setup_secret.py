"""The ``setup_secret`` action: make a NEW key for the connector's key secret and show it once.

The customer's side of the connector (a template parameter) must hold the key the store's
notices send in a header. A stored key is never read back to a person, so a person who has
lost it, or who has none yet, asks for a new one:

``{"action": "setup_secret", "name": "<the secret's name>"}`` answers
``{"name": "<the name>", "value": "<the new key>", "previousValidUntil": <epoch seconds>}``.

The secret's ARN is ``WEBHOOK_KEY_SECRET_ARN``. Its document is
``{"value": "<key>"}`` or ``{"value": "<key>", "previousValidUntil": <epoch seconds>}``: the
endpoint accepts the key in ``value`` and, until ``previousValidUntil``, the one before it
(Secrets Manager's ``AWSPREVIOUS``). The new key and the old key's 24 hours of grace are one
``PutSecretValue``, so the endpoint can never learn the new key without the grace.

**The key is never logged, traced, stored or put in an error.** This module logs nothing; the
refusals carry fixed texts. A new key made less than 60 seconds ago is refused (the endpoint
keeps a key for up to a minute, so a second key now would end the first before it could work).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .errors import WorkerError, invalid

#: The environment variable that names the connector's key secret (set by the platform).
KEY_SECRET_ARN_VARIABLE = "WEBHOOK_KEY_SECRET_ARN"
#: How long the key before the new one keeps working.
GRACE_SECONDS = 86_400
#: A key made less than this long ago is not replaced.
BUSY_SECONDS = 60
#: The new key's length (the same as the other connectors' webhook keys).
KEY_LENGTH = 64


def run(
    *,
    arn: str,
    name: Any,
    secrets: Callable[[], Any],
    now: Callable[[], datetime],
) -> dict[str, Any]:
    """Make and write the new key. ``secrets`` makes the Secrets Manager client when needed."""
    if not arn:
        raise WorkerError(409, "SETUP_NOT_SUPPORTED", "This connector has no key to make")
    if not isinstance(name, str) or not name:
        raise invalid("name is required")
    client = secrets()
    moment = int(now().timestamp())
    _refuse_a_recent_key(_read(client, arn), moment)
    try:
        key = client.get_random_password(PasswordLength=KEY_LENGTH, ExcludePunctuation=True)[
            "RandomPassword"
        ]
        valid_until = moment + GRACE_SECONDS
        client.put_secret_value(
            SecretId=arn,
            SecretString=json.dumps({"value": key, "previousValidUntil": valid_until}),
        )
    except Exception:
        raise _unavailable() from None
    return {"name": name, "value": key, "previousValidUntil": valid_until}


def _read(client: Any, arn: str) -> dict[str, Any]:
    """The secret's current document; a refusal that names no value when it cannot be read."""
    try:
        text = client.get_secret_value(SecretId=arn, VersionStage="AWSCURRENT")["SecretString"]
    except Exception:
        raise _unavailable() from None
    try:
        document = json.loads(text)
    except (TypeError, ValueError):
        document = None
    if (
        not isinstance(document, dict)
        or not isinstance(document.get("value"), str)
        or not document["value"]
    ):
        raise WorkerError(500, "SETUP_SECRET_UNREADABLE", "The key secret is not in its usual form")
    return document


def _refuse_a_recent_key(document: dict[str, Any], moment: int) -> None:
    valid_until = document.get("previousValidUntil")
    if isinstance(valid_until, bool) or not isinstance(valid_until, int | float):
        return
    if float(valid_until).is_integer() and valid_until - GRACE_SECONDS > moment - BUSY_SECONDS:
        raise WorkerError(
            409, "SETUP_SECRET_BUSY", "A key was made less than a minute ago. Try again shortly."
        )


def _unavailable() -> WorkerError:
    return WorkerError(
        502, "SETUP_SECRET_UNAVAILABLE", "The key secret could not be read or written"
    )
