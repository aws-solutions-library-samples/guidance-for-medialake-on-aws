"""Send Email node handler (2.0.0) — Amazon SES v2 transactional email.

The handler runs inside a Lambda that has the ``node_middleware`` layer
mounted at ``/opt/python/``. It reads the resolved ``config`` block off
the :class:`NodeContext`, interpolates ``{{path.to.value}}`` template
variables from the upstream :class:`NodeInput`, parses the free-form
recipient fields into structured address lists, and sends the message
via ``sesv2:send_email``.

Notes:
    * ``ClientError`` is propagated — the middleware's error handler
      catches it, writes ``error.json`` under the execution prefix, and
      surfaces a structured ``{status: "failed", error, retryable}``
      response to Step Functions.
    * Attachments are declared on the manifest but not sent in this
      minimal implementation — a warning is logged when any are present.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only hits when running outside Lambda
    import sys
    from pathlib import Path

    _LAYER_ROOT = (
        Path(__file__).resolve().parents[4]
        / "layers"
        / "node-middleware-python"
        / "python"
    )
    sys.path.insert(0, str(_LAYER_ROOT))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402


logger = logging.getLogger(__name__)

# Matches {{path.to.value}} with optional whitespace around the path.
_VARIABLE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

# Lazily initialised module-level SES v2 client. Tests can monkey-patch
# ``_sesv2_client`` directly to inject a mock.
_sesv2_client: Any = None


def _get_sesv2_client() -> Any:
    """Return a cached ``boto3`` SES v2 client."""
    global _sesv2_client
    if _sesv2_client is None:
        import boto3

        _sesv2_client = boto3.client("sesv2")
    return _sesv2_client


def _resolve_path(data: dict[str, Any], path: str) -> Any:
    """Resolve a dot-separated ``path`` against a nested mapping.

    Returns ``None`` if any segment is missing or a non-mapping value is
    encountered before the path terminates.
    """
    current: Any = data
    for segment in path.split("."):
        if isinstance(current, dict) and segment in current:
            current = current[segment]
        else:
            return None
    return current


def _interpolate(value: str, data: dict[str, Any]) -> str:
    """Substitute ``{{path.to.value}}`` occurrences in ``value``.

    Missing paths resolve to an empty string and a warning is logged.
    Non-string inputs are returned unchanged.
    """
    if not isinstance(value, str):
        return value

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        resolved = _resolve_path(data, path)
        if resolved is None:
            logger.warning("Template variable %r did not resolve", path)
            return ""
        return str(resolved)

    return _VARIABLE_PATTERN.sub(_replace, value)


def _parse_recipients(raw: str) -> list[str]:
    """Split ``raw`` on newlines and commas, trimming whitespace.

    Empty entries are filtered out. Returns an empty list for falsy input.
    """
    if not raw:
        return []
    # Normalise commas to newlines then split once.
    normalised = raw.replace(",", "\n")
    return [line.strip() for line in normalised.splitlines() if line.strip()]


def _build_request(
    *,
    to_list: list[str],
    cc_list: list[str],
    bcc_list: list[str],
    reply_to: str,
    subject: str,
    body: str,
    content_type: str,
    priority: str,
) -> dict[str, Any]:
    """Assemble the ``sesv2:send_email`` request payload."""
    body_key = "Html" if content_type == "html" else "Text"
    request: dict[str, Any] = {
        "FromEmailAddress": os.environ.get("FROM_ADDRESS", "noreply@example.com"),
        "Destination": {
            "ToAddresses": to_list,
            "CcAddresses": cc_list,
            "BccAddresses": bcc_list,
        },
        "Content": {
            "Simple": {
                "Subject": {"Data": subject},
                "Body": {body_key: {"Data": body}},
            },
        },
    }
    if reply_to:
        request["ReplyToAddresses"] = [reply_to]
    if priority:
        request["EmailTags"] = [{"Name": "Priority", "Value": priority}]
    return request


@node_handler
def execute(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Send a transactional email via Amazon SES v2.

    Args:
        ctx: Fully-wired :class:`NodeContext` carrying the resolved config
            block (``to_recipients``, ``cc``, ``bcc``, ``reply_to``,
            ``subject``, ``body``, ``content_type``, ``priority``,
            ``attachments``).
        inputs: Upstream :class:`NodeInput` whose ``data`` dict acts as
            the root namespace for ``{{path.to.value}}`` interpolation.

    Returns:
        A :class:`NodeOutput` whose ``data`` dict reports the SES
        ``MessageId``, the parsed recipient list, the final subject, and
        a ``status`` of ``"sent"``.

    Raises:
        botocore.exceptions.ClientError: Propagated unchanged — the
            middleware translates it into a failed SFN response.
    """
    config = ctx.config
    raw_data = inputs.data or {}

    subject = _interpolate(str(config.get("subject") or ""), raw_data)
    body = _interpolate(str(config.get("body") or ""), raw_data)
    to_raw = _interpolate(str(config.get("to_recipients") or ""), raw_data)
    cc_raw = _interpolate(str(config.get("cc") or ""), raw_data)
    bcc_raw = _interpolate(str(config.get("bcc") or ""), raw_data)
    reply_to = _interpolate(str(config.get("reply_to") or ""), raw_data).strip()

    content_type = str(config.get("content_type") or "html").lower()
    priority = str(config.get("priority") or "normal").lower()

    to_list = _parse_recipients(to_raw)
    cc_list = _parse_recipients(cc_raw)
    bcc_list = _parse_recipients(bcc_raw)

    if not to_list:
        raise ValueError("send-email: at least one recipient is required")

    attachments = config.get("attachments") or {}
    if attachments:
        logger.warning(
            "send-email: attachments are declared (%d) but are not supported",
            len(attachments),
        )

    request = _build_request(
        to_list=to_list,
        cc_list=cc_list,
        bcc_list=bcc_list,
        reply_to=reply_to,
        subject=subject,
        body=body,
        content_type=content_type,
        priority=priority,
    )

    ctx.logger.info(
        "send-email: dispatching",
        extra={
            "recipient_count": len(to_list),
            "cc_count": len(cc_list),
            "bcc_count": len(bcc_list),
            "content_type": content_type,
            "priority": priority,
        },
    )

    response = _get_sesv2_client().send_email(**request)
    message_id = response.get("MessageId", "")

    return NodeOutput(
        data={
            "message_id": message_id,
            "recipients": to_list,
            "subject": subject,
            "status": "sent",
        },
    )
