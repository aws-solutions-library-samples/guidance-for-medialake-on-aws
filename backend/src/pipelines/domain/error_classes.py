"""Error-class taxonomy for step failures (failure legibility).

Maps a step's raw ``error_type`` (the SFN ``Error`` field, which for
middleware-wrapped nodes is the ``NodeError.code``) onto the contract error
taxonomy (``contracts/errors/error-classes.json``):

    throttled | transient | permanent | timeout | contract | credential | stopped

``stopped`` is not a node error: it is the run ending at a ``fail-execution`` step's
``Fail`` state (``PipelineStopped``), which the pipeline's author put there.

An ``error_type`` outside the taxonomy is *unrecognized* — the API surfaces
``classified: false`` so the UI renders the "unrecognized failure" state
instead of guessing. Pure module: no AWS imports, no I/O.
"""

from __future__ import annotations

from typing import Final

__all__ = ["ERROR_CLASS_BY_TYPE", "classify_error_type"]

#: Raw error_type → taxonomy class. Includes the middleware ``Node*Error``
#: codes plus the native SFN/AWS spellings that reach the step record when a
#: failure happens outside the middleware (e.g. a Lambda-level throttle or an
#: SFN state timeout).
ERROR_CLASS_BY_TYPE: Final[dict[str, str]] = {
    # Middleware taxonomy (contracts/errors/error-classes.json)
    "NodeThrottledError": "throttled",
    "NodeTransientError": "transient",
    "NodePermanentError": "permanent",
    "NodeTimeoutError": "timeout",
    "NodeContractError": "contract",
    "NodeCredentialError": "credential",
    # Native AWS / SFN spellings observed on step records
    "Lambda.TooManyRequestsException": "throttled",
    "ThrottlingException": "throttled",
    "States.Timeout": "timeout",
    "Lambda.ServiceException": "transient",
    "Lambda.AWSLambdaException": "transient",
    "Lambda.SdkClientException": "transient",
    "SecretResolutionError": "credential",
    # A fail-execution step's Fail state (domain.native_controls): the run stopped
    # where its author said to, which is not a fault. A redrive stops there again.
    "PipelineStopped": "stopped",
    # A checked join (domain.join_policies) none of whose inputs succeeded.
    "JoinNotSatisfied": "permanent",
}


def classify_error_type(error_type: str | None) -> tuple[str | None, bool]:
    """Classify a raw ``error_type`` into the error-class taxonomy.

    Args:
        error_type: The step's raw error type (SFN ``Error`` field), or
            ``None`` when the step did not fail.

    Returns:
        ``(error_class, classified)`` — ``(None, False)`` when there is no
        error at all; ``(<class>, True)`` for a recognized type; and
        ``(None, False)`` for an unrecognized failure (the caller
        distinguishes "no error" from "unrecognized" by the presence of
        ``error_type`` on the record).
    """
    if not error_type:
        return None, False
    error_class = ERROR_CLASS_BY_TYPE.get(error_type)
    if error_class is None:
        return None, False
    return error_class, True
