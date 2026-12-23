"""The bounded, read-only ``check_setup`` action.

Answers ``{"ok": bool, "checks": [{"name", "status", "code", "message"}]}`` with the rows the
platform expects (``backend/src/connectors/domain/setup_check.py``):

* ``sign_in`` and ``read``: asked of the store (:meth:`ObjectStore.check_access`), which
  signs in and reads one page of the listing;
* ``events``: ``pass`` once a hint for this connector's bucket has arrived, else ``warn``
  (``NO_EVENT_YET``). Nothing in the customer's cloud can be read back with read-only
  rights to prove the subscription exists, so "none yet" never blocks: the first real
  event, or the scheduled full check, settles it.

A check that fails to answer is a ``fail`` row with a short code, never an exception.
"""

from __future__ import annotations

from typing import Any

from .errors import StoreError
from .state import Rows
from .store import AccessCheck, ObjectStore

PASS = "pass"
WARN = "warn"
FAIL = "fail"


def run(store: ObjectStore, rows: Rows) -> dict[str, Any]:
    try:
        checks = list(store.check_access())
    except StoreError as exc:
        checks = [AccessCheck("sign_in", FAIL, getattr(exc, "code", "") or "STORE_ERROR", "")]
    except Exception as exc:
        checks = [AccessCheck("sign_in", FAIL, "CHECK_FAILED", type(exc).__name__)]
    failed = any(check.status == FAIL for check in checks)
    if failed and not any(check.name == "read" for check in checks):
        checks.append(AccessCheck("read", FAIL, "SIGN_IN_FAILED", "Not tried: the sign-in failed"))
    hint_at = (rows.stream() or {}).get("last_hint_at")
    if hint_at:
        checks.append(AccessCheck("events", PASS, "", f"The last event arrived at {hint_at}"))
    else:
        checks.append(
            AccessCheck(
                "events",
                WARN,
                "NO_EVENT_YET",
                "No event has arrived yet. Upload a test object to the bucket to confirm "
                "that events reach Media Lake.",
            )
        )
    wire = [check.as_wire() for check in checks]
    return {"ok": not any(c["status"] == FAIL for c in wire), "checks": wire}
