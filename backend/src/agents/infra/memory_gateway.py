"""AgentCore Memory adapter for the Agents Service.

Wraps boto3 `bedrock-agentcore` client for short-term memory operations:
- create_event: persist a conversational event (user or assistant message)
- list_events: retrieve conversation history for a session

Uses the RuntimeGateway helpers for actor_id and session_id derivation.

"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

_MEMORY_ID_ENV = "INTERFACE_AGENT_MEMORY_ID"
_REGION_ENV = "AWS_REGION"

# Minimum runtime session ID length (AgentCore requires >= 33 chars)
_MIN_SESSION_ID_LENGTH = 33

# AgentCore Memory session retention: the event expiration window,
# in days, bounded to 7..365. Set from ``agents.session_retention_days`` via the
# SESSION_RETENTION_DAYS environment variable, read at call time.
_SESSION_RETENTION_ENV = "SESSION_RETENTION_DAYS"
SESSION_RETENTION_MIN_DAYS = 7
SESSION_RETENTION_MAX_DAYS = 365
SESSION_RETENTION_DEFAULT_DAYS = 90


def session_retention_days() -> int:
    """The AgentCore Memory session retention in days, clamped to 7..365.

    Read from ``SESSION_RETENTION_DAYS`` at call time; an unset, non-numeric or
    out-of-range value is clamped into the 7..365 bounds, defaulting to 90.
    """
    raw = os.environ.get(_SESSION_RETENTION_ENV, "")
    try:
        days = int(raw)
    except (TypeError, ValueError):
        days = SESSION_RETENTION_DEFAULT_DAYS
    return max(SESSION_RETENTION_MIN_DAYS, min(SESSION_RETENTION_MAX_DAYS, days))


class MemoryGateway:
    """Adapter for AgentCore Memory short-term event operations."""

    def __init__(
        self,
        memory_id: str | None = None,
        region: str | None = None,
    ) -> None:
        self._memory_id = memory_id or os.environ.get(_MEMORY_ID_ENV, "")
        self._region = region or os.environ.get(_REGION_ENV, "us-east-1")
        self._client = None

    @property
    def client(self):
        """Lazy-init the bedrock-agentcore boto3 client."""
        if self._client is None:
            self._client = boto3.client(
                "bedrock-agentcore",
                region_name=self._region,
            )
        return self._client

    @property
    def memory_id(self) -> str:
        return self._memory_id

    @property
    def session_retention_days(self) -> int:
        """AgentCore Memory session retention in days, clamped to 7..365.

        The ``expiration_duration`` the Memory resource is provisioned with; read
        at call time from ``SESSION_RETENTION_DAYS``.
        """
        return session_retention_days()

    # ------------------------------------------------------------------
    # Actor / Session ID derivation (mirrors RuntimeGateway)
    # ------------------------------------------------------------------

    @staticmethod
    def build_actor_id(tenant_id: str, user_id: str) -> str:
        """Build the AgentCore Memory actor_id (tenant-first).

        Format: tenant/{tenantId}/user/{userId}
        Uses '/' separator (allowed by AgentCore regex: [a-zA-Z0-9-_/])
        """
        return f"tenant/{tenant_id}/user/{user_id}"

    @staticmethod
    def build_session_id(ui_session_id: str) -> str:
        """The session ID is a UUID v4 (≥33 chars) — used directly.

        No derivation needed. The same UUID is used for DDB, Runtime, and Memory.
        """
        return ui_session_id

    # ------------------------------------------------------------------
    # create_event — persist a single conversational event
    # ------------------------------------------------------------------

    def create_event(
        self,
        tenant_id: str,
        user_id: str,
        ui_session_id: str,
        role: str,
        content: str,
        metadata: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Persist a conversational event to AgentCore Memory STM.

        Args:
            tenant_id: The tenant for isolation.
            user_id: The user who owns this conversation.
            ui_session_id: The frontend session ID (will be derived to runtime ID).
            role: 'USER' or 'ASSISTANT' or 'TOOL' or 'OTHER'.
            content: The text content of the message.
            metadata: Optional key-value metadata to attach.

        Returns:
            The created event dict from AgentCore.
        """
        actor_id = self.build_actor_id(tenant_id, user_id)
        session_id = self.build_session_id(ui_session_id)

        payload = [
            {
                "conversational": {
                    "content": {"text": content},
                    "role": role.upper(),
                }
            }
        ]

        kwargs: dict[str, Any] = {
            "memoryId": self._memory_id,
            "actorId": actor_id,
            "sessionId": session_id,
            "eventTimestamp": datetime.now(UTC),
            "payload": payload,
        }

        if metadata:
            kwargs["metadata"] = {k: {"stringValue": v} for k, v in metadata.items()}

        logger.info(
            "Creating memory event",
            extra={
                "memory_id": self._memory_id,
                "actor_id": actor_id,
                "session_id": session_id[:30],
                "role": role,
                "content_len": len(content),
            },
        )

        response = self.client.create_event(**kwargs)
        return response.get("event", {})

    # ------------------------------------------------------------------
    # list_events — retrieve conversation history for a session
    # ------------------------------------------------------------------

    def list_events(
        self,
        tenant_id: str,
        user_id: str,
        ui_session_id: str,
        max_results: int = 50,
        next_token: str | None = None,
        include_payloads: bool = True,
    ) -> dict[str, Any]:
        """List conversation events for a session from AgentCore Memory.

        Args:
            tenant_id: The tenant for isolation.
            user_id: The user who owns this conversation.
            ui_session_id: The frontend session ID.
            max_results: Maximum events to return (default 50).
            next_token: Pagination token from a previous call.
            include_payloads: Whether to include message content (default True).

        Returns:
            Dict with 'events' list and optional 'nextToken'.
        """
        actor_id = self.build_actor_id(tenant_id, user_id)
        session_id = self.build_session_id(ui_session_id)

        kwargs: dict[str, Any] = {
            "memoryId": self._memory_id,
            "actorId": actor_id,
            "sessionId": session_id,
            "includePayloads": include_payloads,
            "maxResults": max_results,
        }

        if next_token:
            kwargs["nextToken"] = next_token

        logger.info(
            "Listing memory events",
            extra={
                "memory_id": self._memory_id,
                "actor_id": actor_id,
                "session_id": session_id[:30],
                "max_results": max_results,
            },
        )

        response = self.client.list_events(**kwargs)

        events = response.get("events", [])
        logger.info(f"Retrieved {len(events)} events from AgentCore Memory")

        return {
            "events": events,
            "nextToken": response.get("nextToken"),
        }

    # ------------------------------------------------------------------
    # delete_actor_events — erase every event of an actor
    # ------------------------------------------------------------------

    def delete_actor_events(self, tenant_id: str, user_id: str) -> int:
        """Delete every AgentCore Memory event for one actor (deprovision).

        A memory actor is per-user-per-agent (``tenant/{t}/user/{u}``, built by
        :meth:`build_actor_id`), so the tenant-deprovision eraser calls this once
        per ``(user_id, agent_id)`` on the tenant's sessions. It enumerates the
        actor's sessions (``list_sessions``), then each session's events
        (``list_events`` with ``includePayloads=False`` — ids are all that a
        delete needs), and deletes each with ``delete_event``. Returns the number
        of events deleted.

        Best-effort at the call site: the deprovision handler counts what this
        deletes and still acks, so a transient Memory error does not strand the
        cascade. A missing ``memory_id`` yields zero (nothing to delete).
        """
        if not self._memory_id:
            return 0
        actor_id = self.build_actor_id(tenant_id, user_id)
        deleted = 0
        for session_id in self._list_actor_sessions(actor_id):
            deleted += self._delete_session_events(actor_id, session_id)
        return deleted

    def _list_actor_sessions(self, actor_id: str) -> list[str]:
        """Every session id for an actor in this Memory resource (paginated)."""
        sessions: list[str] = []
        next_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "memoryId": self._memory_id,
                "actorId": actor_id,
                "maxResults": 100,
            }
            if next_token:
                kwargs["nextToken"] = next_token
            response = self.client.list_sessions(**kwargs)
            sessions.extend(
                s["sessionId"] for s in response.get("sessionSummaries", []) if s.get("sessionId")
            )
            next_token = response.get("nextToken")
            if not next_token:
                return sessions

    def _delete_session_events(self, actor_id: str, session_id: str) -> int:
        """Delete every event of one (actor, session); return the count."""
        deleted = 0
        next_token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "memoryId": self._memory_id,
                "actorId": actor_id,
                "sessionId": session_id,
                "includePayloads": False,
                "maxResults": 100,
            }
            if next_token:
                kwargs["nextToken"] = next_token
            response = self.client.list_events(**kwargs)
            for event in response.get("events", []):
                event_id = event.get("eventId")
                if not event_id:
                    continue
                self.client.delete_event(
                    memoryId=self._memory_id,
                    actorId=actor_id,
                    sessionId=session_id,
                    eventId=event_id,
                )
                deleted += 1
            next_token = response.get("nextToken")
            if not next_token:
                return deleted

    # ------------------------------------------------------------------
    # Helper: convert AgentCore events to our chat message format
    # ------------------------------------------------------------------

    @staticmethod
    def events_to_messages(events: list[dict]) -> list[dict[str, Any]]:
        """Convert AgentCore Memory events to our frontend message format.

        Returns each message with its **content blocks intact**, not flattened to a
        string. That is the whole point of this function's current shape.

        ``AgentCoreMemorySessionManager`` does not store text — it JSON-serialises the
        entire Strands ``SessionMessage`` into the conversational event's ``text``
        field, and ``SessionMessage.message`` is a full Bedrock Converse message whose
        content blocks include ``text``, ``toolUse``, ``toolResult``, ``image`` and
        ``document``. The previous implementation joined only the ``text`` blocks and
        dropped the rest, then skipped any message that had no text at all — which is
        exactly the message carrying a tool result, so whole turns disappeared from
        history rather than merely losing their formatting.

        Each returned message carries both forms:

        * ``content`` — the Converse blocks, verbatim, for callers that render them.
        * ``text``    — the joined prose, so callers that only want a summary or a
          title keep working unchanged. Keeping both makes this additive at the API
          boundary instead of a breaking change.

        Handled payload shapes:

        1. ``payload[].conversational.content.text`` holding a JSON ``SessionMessage``
           (the normal case for the Strands session manager).
        2. The same, holding plain text (events written by :meth:`create_event`).
        3. ``payload[].blob`` — used for agent/session STATE snapshots, and for
           messages above ``CONVERSATIONAL_MAX_SIZE``. State snapshots are skipped;
           messages are parsed.
        4. A raw JSON string payload item.
        """
        messages: list[dict[str, Any]] = []

        for event in events:
            event_id = event.get("eventId", "")
            timestamp = event.get("eventTimestamp")

            if isinstance(timestamp, datetime):
                ts_str = timestamp.isoformat()
            elif timestamp:
                ts_str = str(timestamp)
            else:
                ts_str = datetime.now(UTC).isoformat()

            for item in event.get("payload", []) or []:
                parsed = MemoryGateway._parse_payload_item(item)
                if parsed is None:
                    continue
                role, blocks = parsed
                message = MemoryGateway._build_message(event_id, role, blocks, ts_str)
                if message is not None:
                    messages.append(message)

        return messages

    # ------------------------------------------------------------------
    # events_to_messages helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _content_blocks(content_field: Any) -> list[dict[str, Any]]:
        """Normalize a Converse ``content`` field to a list of blocks.

        A string content field is wrapped as a single ``text`` block so downstream
        code has one shape to handle rather than two.
        """
        if isinstance(content_field, list):
            return [b for b in content_field if isinstance(b, dict)]
        if isinstance(content_field, str) and content_field:
            return [{"text": content_field}]
        return []

    @staticmethod
    def _parse_payload_item(item: Any) -> tuple[str, list[dict[str, Any]]] | None:
        """Extract ``(role, content_blocks)`` from one payload item, or None to skip."""
        import json as _json

        # A raw JSON string payload item.
        if isinstance(item, str):
            try:
                parsed = _json.loads(item)
            except (ValueError, TypeError):
                return None
            msg = parsed.get("message", parsed) if isinstance(parsed, dict) else {}
            return (
                str(msg.get("role", "other")).lower(),
                MemoryGateway._content_blocks(msg.get("content")),
            )

        if not isinstance(item, dict):
            return None

        conversational = item.get("conversational")
        if conversational:
            role = str(conversational.get("role", "OTHER")).lower()
            text = (conversational.get("content") or {}).get("text", "")
            if isinstance(text, str) and text.startswith("{"):
                try:
                    parsed = _json.loads(text)
                    msg = parsed.get("message", parsed)
                    return (
                        str(msg.get("role", role)).lower(),
                        MemoryGateway._content_blocks(msg.get("content")),
                    )
                except (ValueError, TypeError, AttributeError):
                    pass  # Not a SessionMessage — fall through to plain text.
            return (role, MemoryGateway._content_blocks(text))

        blob = item.get("blob")
        if blob:
            raw = blob.get("value", "") if isinstance(blob, dict) else blob
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8")
            try:
                parsed = _json.loads(raw) if isinstance(raw, str) else raw
            except (ValueError, TypeError):
                return None
            if not isinstance(parsed, dict):
                return None
            # Agent/session STATE snapshots share the blob channel with oversized
            # messages. They are not conversation and must not surface as turns.
            if "conversation_manager_state" in parsed or "_internal_state" in parsed:
                return None
            msg = parsed.get("message", parsed)
            return (
                str(msg.get("role", "other")).lower(),
                MemoryGateway._content_blocks(msg.get("content")),
            )

        return None

    @staticmethod
    def _build_message(
        event_id: str, role: str, blocks: list[dict[str, Any]], ts_str: str
    ) -> dict[str, Any] | None:
        """Assemble one frontend message, or None when there is nothing to show.

        A message is kept when it has ANY block. It is dropped only when it has none —
        the old ``if text:`` guard dropped tool-only messages, which is how history
        lost the turns that carried generated media.
        """
        if not blocks:
            return None
        text = " ".join(b["text"] for b in blocks if isinstance(b.get("text"), str)).strip()
        return {
            "eventId": event_id,
            "role": role,
            "content": blocks,
            "text": text,
            "timestamp": ts_str,
        }
