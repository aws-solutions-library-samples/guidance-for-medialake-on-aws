"""Prompt events through the transactional outbox.

``PromptService._publish`` used to call ``publish_event`` and swallow any failure,
so a bus error silently lost ``PromptVersionPublished`` and the projections built
from it (Templates lineage) missed the change. This publisher records the event
as an outbox row **before** it tries the bus, then clears the row once the bus
accepts it. A rejected or unsent event keeps its row, and the outbox sweeper
(``workers/outbox_sweep``) republishes it with the same ``event_id``.

Without an outbox table configured (local tests) it falls back to a direct
publish, so the domain layer never has to know which path is wired.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.events import publish_event
from shared_utilities.outbox import entry_for, outbox_table_name, publish_and_clear

logger = Logger(child=True)


class OutboxPublisher:
    def __init__(self, table_name: str | None = None) -> None:
        self.table_name = table_name if table_name is not None else outbox_table_name()
        self._table: Any = None

    def _outbox_table(self) -> Any:
        if self._table is None:
            import boto3

            self._table = boto3.resource("dynamodb").Table(self.table_name)
        return self._table

    def publish(self, event: Any) -> None:
        if not self.table_name:
            publish_event(event)
            return
        entry = entry_for(event)
        self._outbox_table().put_item(Item=entry.item())
        publish_and_clear([entry], table_name=self.table_name)
