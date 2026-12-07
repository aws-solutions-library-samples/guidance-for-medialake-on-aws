"""The 400 a save returns when the pipeline does not validate.

It used to be ``raise BadRequestError(str(errors))`` — a Python list rendered as
a string inside Powertools' own ``{"statusCode": 400, "message": "..."}`` body.
The client's error normaliser looks for the standard ``{"error": {...}}``
envelope, found none, and fell back to "HTTP 400 error", so the canvas could
only ever say "Couldn't save the pipeline". The reason — "Required input
'upstream_result' on node 'presign_2' has no incoming connections" — was in
the response and never reached the user.

This returns the standard envelope instead. ``message`` is readable on its own
(the first problem, and how many more there are); ``details`` carries every
error as ``{code, message, instanceId?}`` so the canvas can list them and point
at the node each one is about.
"""

from __future__ import annotations

from typing import Any

from shared_utilities import error_response

#: Code for "the pipeline did not validate". The individual PIPE_0xx codes are in
#: ``details``; this one names the kind of refusal, as other domains' codes do.
VALIDATION_FAILED = "PIPE_VALIDATION_FAILED"


def validation_failed_response(errors: list[Any]):
    """400 with every validation error, readable and machine-usable."""
    details: list[dict[str, Any]] = []
    for e in errors:
        entry: dict[str, Any] = {"code": e.code, "message": e.message}
        instance_id = getattr(e, "instance_id", None)
        if instance_id:
            entry["instanceId"] = instance_id
        # The setting it is about and its scope, and the values the
        # message names, for a client that words it in the reader's language.
        field_name = getattr(e, "field", None)
        if field_name:
            entry["field"] = field_name
            scope = getattr(e, "field_scope", None)
            if scope in ("parameter", "step"):
                entry["fieldScope"] = scope
        params = getattr(e, "params", None)
        if params:
            entry["params"] = dict(params)
        details.append(entry)

    first = details[0]["message"] if details else "The pipeline did not validate."
    more = len(details) - 1
    message = first if more <= 0 else f"{first} (and {more} more problem{'s' if more > 1 else ''})"
    return error_response(400, VALIDATION_FAILED, message, details=details)
