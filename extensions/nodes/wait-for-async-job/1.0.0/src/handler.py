"""Wait-for-async-job Lambda handler.

This platform node pauses pipeline execution using SFN ``.waitForTaskToken``
until an external job completes. The ``@async_wait_handler`` decorator handles
the full lifecycle:

1. Extract ``taskToken`` from the SFN event
2. Read upstream ``input.json`` to obtain the job_handle
3. Write a ``pending_jobs`` DynamoDB record with the task token
4. Check the S3 completion buffer for early arrivals
5. If buffered: call SendTaskSuccess/Failure immediately

The user code below only needs to:
- Extract ``event_source`` and ``job_id`` from the input data
- Validate that both fields are present and non-empty
- Return a ``WaitRegistration`` with those values

"""

from __future__ import annotations

from typing import Any

from node_middleware import AsyncWaitContext, WaitRegistration, async_wait_handler


@async_wait_handler
def handler(ctx: AsyncWaitContext, inputs: dict[str, Any]) -> WaitRegistration:
    """Extract job_handle from upstream and register for async completion.

    The @async_wait_handler decorator handles:
    - taskToken extraction from SFN event
    - pending_jobs DynamoDB record creation
    - Buffered completion check
    - SendTaskSuccess/Failure on early arrival

    This user code only needs to extract the job handle fields.

    Args:
        ctx: Execution context with task_token, pipeline identity, S3 helpers,
            and resolved configuration.
        inputs: The upstream node output data dict containing event_source
            and job_id fields from the submit node's job_handle output.

    Returns:
        WaitRegistration with event_source, job_id, and optional metadata.

    Raises:
        ValueError: If event_source or job_id is missing or empty.
    """
    # --- Dry-run mode: validate structure only, return mock registration ---
    if ctx.config.get("dry_run"):
        event_source = inputs.get("event_source", "")
        job_id = inputs.get("job_id", "")

        if not event_source or not job_id:
            raise ValueError(
                f"Invalid job_handle: missing event_source or job_id. "
                f"Got: event_source={event_source!r}, job_id={job_id!r}"
            )

        if ctx.logger:
            ctx.logger.info(
                "dry_run mode: validated job_handle structure, returning mock registration",
                extra={"event_source": event_source, "job_id": job_id},
            )

        return WaitRegistration(
            event_source=event_source,
            job_id=job_id,
            metadata={"dry_run": True},
        )

    # --- Normal mode: extract job_handle fields ---
    event_source = inputs.get("event_source")
    job_id = inputs.get("job_id")

    if not event_source or not job_id:
        raise ValueError(
            f"Invalid job_handle: missing event_source or job_id. "
            f"Got: event_source={event_source!r}, job_id={job_id!r}"
        )

    # Extract optional metadata from the job_handle
    metadata = inputs.get("metadata", {})

    if ctx.logger:
        ctx.logger.info(
            "Extracted job_handle for async wait registration",
            extra={
                "event_source": event_source,
                "job_id": job_id,
                "has_metadata": bool(metadata),
            },
        )

    return WaitRegistration(
        event_source=event_source,
        job_id=job_id,
        metadata=metadata if isinstance(metadata, dict) else {},
    )
