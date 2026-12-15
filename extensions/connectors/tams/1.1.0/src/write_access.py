"""The write integration of webhook mode, and the checks it must pass before any use.

1.0.0 writes nothing to the store for derived assets (the Default TAMS Pipeline's nodes
do, with their own credential path); the write integration's one use here is the store
webhook (``webhook`` purpose: read and write, never admin). The rules are
:func:`shared_utilities.tams.write_credential_problem`, which the integrations service's
connection probe also applies when the integration is set.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.tams import write_credential_problem


class WriteRefused(Exception):
    """The write integration cannot be used; nothing is written."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


#: The store webhook of webhook mode: read and write scopes.
WEBHOOK = "webhook"

_REQUIRED_MESSAGE = "Webhook mode needs a write integration"
_DIFFERENT_STORE = "The write integration names a different store from the read integration"
_WEBHOOK_SCOPES_MESSAGE = (
    "The write integration's scopes must be tams-api/read and tams-api/write, "
    "without tams-api/admin"
)
_PROBLEM_MESSAGES = {
    "different_store": _DIFFERENT_STORE,
    "scope_missing": _WEBHOOK_SCOPES_MESSAGE,
    "admin_granted": _WEBHOOK_SCOPES_MESSAGE,
}


def check_write_integration(settings: Any) -> str:
    """The write integration's id, or :class:`WriteRefused` (missing, or the read one)."""
    write_id = getattr(settings, "write_integration_id", None)
    if not write_id:
        raise WriteRefused("WRITE_INTEGRATION_REQUIRED", _REQUIRED_MESSAGE)
    if write_id == settings.integration_id:
        raise WriteRefused(
            "WRITE_INTEGRATION_INVALID",
            "The write integration must be a different integration from the store's",
        )
    return write_id


def check_write_config(config: Any, *, read_endpoint: str) -> None:
    """Refuse a write credential for another store, or with the wrong scopes."""
    problem = write_credential_problem(config, read_endpoint=read_endpoint, purpose=WEBHOOK)  # type: ignore[arg-type]
    if problem is None:
        return
    raise WriteRefused("WRITE_INTEGRATION_INVALID", _PROBLEM_MESSAGES[problem.kind])
