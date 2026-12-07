"""The audit domain's cold schema in S3 Tables and 3).

The ONE declaration of the audit Iceberg table. The CDK construct that creates
the table (``ColdTier`` constants load this file by path) and the archiver that
writes it both read it, so the two cannot drift. No third-party imports: the
infra package loads it without the Lambda layers.
"""

from __future__ import annotations

#: The Iceberg table inside the audit namespace.
EVENTS_TABLE = "events"

#: One audit event. ``detail`` is the event's detail as canonical JSON text: the
#: audit service keeps every platform event, and their details share no shape.
EVENTS_COLUMN_TYPES: dict[str, str] = {
    "tenant_id": "varchar",
    "event_id": "varchar",
    "source": "varchar",
    "detail_type": "varchar",
    "occurred_at": "varchar",
    "event_date": "varchar",
    "source_region": "varchar",
    "source_account_id": "varchar",
    "detail": "varchar",
}

#: The natural key, and the MERGE predicate: an EventBridge event id is unique.
EVENTS_KEY_COLUMNS: tuple[str, ...] = ("tenant_id", "event_id")

#: The column a date-bounded query or a retention DELETE compares.
EVENTS_DATE_COLUMN = "event_date"
