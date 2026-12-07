"""Opening a review from a node: one request builder and one error mapping.

Every node that asks for a human review (``human-review``, ``identity-review``,
``resolve-entities``) calls ``POST /v1/reviews``. Each used to build its own body and
map the answer its own way: one raised ``RuntimeError`` on a 503 where another raised
``NodeTransientError``, one forgot the ``/v1`` stage and got a bare 403 on every call,
and all three sent the team assignment the Review Service no longer has. This module is
the one place that knows the wire.

A review always lives in a queue. A node names the queue (or leaves it to the review
type's default, then General) and may name people; with nobody named the review waits
in its queue until a member claims it.

Usage::

    from medialake_node_core.reviews import create_review, review_request

    body = review_request(
        type_id="identity_merge",
        title="Same person? A. Example",
        assets=[{"assetId": asset_id, "role": "primary"}],
        queue_id=config.get("queueId"),
        assignees=config.get("assignees"),
        workflow_execution_id=ctx.execution_id,
        pipeline_id=ctx.pipeline_id,
        purpose="identity.merge",
    )
    created = create_review(ctx.http, body)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

from medialake_node_core.errors import NodeContractError, NodePermanentError, raise_for_status
from medialake_node_core.service_urls import get_base_url

__all__ = [
    "DUPLICATE_REVIEW_CODE",
    "REVIEW_SERVICE_URL_ENV",
    "ReviewCreation",
    "create_review",
    "review_request",
    "reviews_endpoint",
]

#: Explicit override for the Reviews API base URL; the shared gateway otherwise.
REVIEW_SERVICE_URL_ENV = "REVIEW_SERVICE_URL"

#: The Review Service's error code for a second review on one workflow execution.
DUPLICATE_REVIEW_CODE = "DUPLICATE_REVIEW"

#: The API Gateway stage the Reviews API is deployed under.
_STAGE = "/v1"

_PATH = "/reviews"

#: Fields of the old assignment model. The API refuses them (``extra=forbid``), so a
#: caller still sending one is told here, with the reason, instead of by a 400.
_REMOVED_FIELDS = frozenset({"assignmentType", "teamId", "team"})

#: A 404 from POST /reviews names configuration that does not exist (a queue or review
#: type id); retrying cannot create it.
_NOT_FOUND_CODES = frozenset({"QUEUE_NOT_FOUND", "REVIEW_TYPE_NOT_FOUND"})


def reviews_endpoint() -> str:
    """The absolute ``POST /v1/reviews`` URL.

    ``REVIEW_SERVICE_URL`` when set, otherwise the shared API Gateway base
    (``PLATFORM_API_BASE_URL`` or its legacy fallbacks). The deploy worker injects
    ``PLATFORM_API_BASE_URL`` with the ``/v1`` stage already on it, while the legacy
    variables and an explicit override may be a bare origin. The stage is appended
    only when the base does not already end with it: without it API Gateway answers a
    bare 403 before the authorizer runs, and with it twice (``/v1/v1/reviews``) it
    answers 404 "No method found matching route v1/reviews".

    Raises:
        RuntimeError: no base URL is configured.
    """
    explicit = os.environ.get(REVIEW_SERVICE_URL_ENV, "").strip().rstrip("/")
    base = explicit or get_base_url()
    if urlparse(base).path.rstrip("/") != _STAGE:
        base = f"{base}{_STAGE}"
    return f"{base}{_PATH}"


def review_request(
    *,
    type_id: str,
    title: str,
    assets: list[dict[str, Any]],
    queue_id: str | None = None,
    assignees: Any = None,
    step_token: str | None = None,
    workflow_execution_id: str | None = None,
    pipeline_id: str | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """The ``POST /reviews`` body: camelCase, tenant-free, empty values left out.

    Tenant identity is never in the body; it rides the signed ``X-Tenant-Id`` header the
    middleware HTTP client sets. Leaving out empty values lets the API's defaults apply
    (its request model forbids unknown fields and rejects some empty ones).

    Args:
        type_id: The review type id.
        title: Shown to reviewers; cut to the API's 255 characters.
        assets: ``{assetId, role?, ...}`` entries.
        queue_id: The queue; omitted, the review type's default queue, then General.
        assignees: User ids, or a single id; blanks dropped. Omitted or empty, the
            review waits unassigned in its queue.
        step_token: A Step Functions task token the review resumes on decision.
        workflow_execution_id: The workflow execution, for duplicate detection.
        pipeline_id: The pipeline, for the reviewer's context.
        **fields: Any other request field, already camelCase (``priority``, ``dueAt``,
            ``instructions``, ``purpose``, ``identityMerge``, ...).

    Raises:
        ValueError: a removed assignment field (``assignmentType``, ``teamId``) or no
            ``type_id``.
    """
    removed = sorted(_REMOVED_FIELDS & fields.keys())
    if removed:
        raise ValueError(
            f"review_request: {', '.join(removed)} no longer exist; a review lives in a "
            "queue (queue_id) and may name assignees, and teams work through queue membership"
        )
    if not str(type_id or "").strip():
        raise ValueError("review_request: type_id is required")
    body: dict[str, Any] = {
        "title": str(title or "")[:255],
        "typeId": str(type_id).strip(),
        "assets": list(assets or []),
    }
    optional = {
        "queueId": str(queue_id).strip() if queue_id else None,
        "assignees": _ids(assignees),
        "stepToken": step_token,
        "workflowExecutionId": workflow_execution_id,
        "pipelineId": pipeline_id,
        **fields,
    }
    body.update({k: v for k, v in optional.items() if v not in (None, "", [], {})})
    return body


@dataclass(frozen=True)
class ReviewCreation:
    """What ``POST /reviews`` did.

    ``outcome`` is one of:

    - ``created``: a new review (``review_id``);
    - ``resumed``: this task already created it, a re-drive (``review_id``);
    - ``already_open``: an open review already covers this request and no task token
      was sent, so nothing waits on either (``existing_ids``);
    - ``refused``: the service refused the request for a reason a retry will not change
      (only with ``tolerate_refusal``; ``message`` says why).
    """

    outcome: Literal["created", "resumed", "already_open", "refused"]
    status: int
    review_id: str | None = None
    existing_ids: list[str] = field(default_factory=list)
    message: str = ""


def create_review(
    http: Any,
    body: dict[str, Any],
    *,
    tolerate_refusal: bool = False,
    endpoint: str | None = None,
) -> ReviewCreation:
    """``POST /v1/reviews`` and map the answer onto the node error contract.

    - 2xx: ``created``. A success without a ``reviewId`` breaks the API contract and
      raises :class:`NodeContractError`.
    - 409 ``DUPLICATE_REVIEW``: with a task token, ``resumed`` when the stored token is
      this one (a re-drive), otherwise :class:`NodePermanentError` (a genuine duplicate,
      which a retry repeats); without a token, ``already_open``.
    - 404 for a queue or review type that does not exist: :class:`NodePermanentError`.
    - 429 and 5xx: :class:`NodeThrottledError` / :class:`NodeTransientError`, retried.
    - Any other refusal raises the contract class for its status, or with
      ``tolerate_refusal`` returns ``refused`` for a node whose real work is done and
      should not be retried for a review configuration problem.

    Args:
        http: The middleware HTTP client (``ctx.http``).
        body: From :func:`review_request`.
        tolerate_refusal: Report a deterministic refusal instead of raising.
        endpoint: Override :func:`reviews_endpoint` (tests).
    """
    response = http.post(endpoint or reviews_endpoint(), json=body)
    status = int(getattr(response, "status_code", 0) or 0)
    payload = _json(response)
    error = (payload.get("error") or {}) if isinstance(payload, dict) else {}
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code") or "")
    message = str(error.get("message") or "")

    if 200 <= status < 300:
        review_id = _review_id(payload)
        if not review_id:
            raise NodeContractError(
                "Review Service answered success without a reviewId, so there is no review "
                "to resume or report"
            )
        return ReviewCreation("created", status, review_id=review_id)

    if status == 409 and code == DUPLICATE_REVIEW_CODE:
        details = error.get("details") or {}
        details = details if isinstance(details, dict) else {}
        ids = [str(i) for i in details.get("reviewIds") or []]
        token = body.get("stepToken")
        if not token:
            return ReviewCreation("already_open", status, existing_ids=ids, message=message)
        if token in (details.get("stepTokens") or []) and ids:
            return ReviewCreation("resumed", status, review_id=ids[0], existing_ids=ids)
        raise NodePermanentError(
            "Review Service: DUPLICATE_REVIEW for this workflow execution with a different "
            "task token; a genuine duplicate, which a retry would repeat"
        )

    if status == 429 or status >= 500 or not tolerate_refusal:
        if status == 404 and code in _NOT_FOUND_CODES:
            raise NodePermanentError(f"Review Service: {message or code}")
        raise_for_status(response, service="Review Service", action="creating a review")
        # A status below 400 that is not a success (1xx/3xx) says nothing usable.
        raise NodeContractError(f"Review Service answered HTTP {status} creating a review")

    return ReviewCreation("refused", status, message=message or code or f"HTTP {status}")


def _ids(value: Any) -> list[str]:
    if value is None:
        return []
    items = [value] if isinstance(value, str) else list(value)
    return [s for s in (str(i).strip() for i in items) if s]


def _json(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # a non-JSON body says nothing more than its status
        return {}


def _review_id(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data")
    if isinstance(data, dict) and data.get("reviewId"):
        return str(data["reviewId"])
    return str(payload.get("reviewId") or "")
