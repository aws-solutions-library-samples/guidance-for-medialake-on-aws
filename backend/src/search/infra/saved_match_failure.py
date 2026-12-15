"""A saved match whose stored rule no longer validates moves to ``failed``, once.

A rule can name a field that later leaves the rule field catalog. Re-validating it then fails
for as long as the rule exists, so raising (and dead-lettering) on every pass only repeats the
same news. Instead the row is marked failed with the reason and the removed fields, one
``SavedMatchFailed`` event tells the owner, and one warning is logged, all at the transition.
Every later pass finds the row failed and skips it quietly. A failed saved match has no
percolator document and adds nothing; a new version of the rule, or its deletion, ends it.

The event is published before the row is marked, so a failure between the two repeats the
event on retry (the consumer applies it idempotently) instead of losing it.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger
from domain import saved_match_events
from domain.rule_document import RuleDocumentError, RuleViolation, ViolationCode
from domain.saved_match import SavedMatchRecord, classify_failure
from infra import saved_match_index, saved_match_store

from shared_utilities.events import publish_events

logger = Logger(child=True)

__all__ = ["fail"]


def fail(record: SavedMatchRecord, error: Exception) -> bool:
    """Mark ``record`` failed. ``True`` when this call made the transition.

    ``error`` is the validation error of the stored rule. The percolator document, if any, is
    removed by the registrar when it sees the failed row on the stream, and by the
    re-registration sweep.

    Raises:
        RuntimeError: the bus did not take the event; the caller's retry repeats it.
    """
    violations = (
        error.violations
        if isinstance(error, RuleDocumentError)
        else (RuleViolation(ViolationCode.MALFORMED, "$", str(error)),)
    )
    reason, fields = classify_failure(violations)
    event = saved_match_events.failed(
        tenant_id=record.tenant_id,
        saved_match_id=record.saved_match_id,
        owner_ref=record.owner_ref,
        version=record.saved_match_version,
        reason=reason,
        failed_fields=fields,
    )
    if any(event_id is None for event_id in publish_events([event])):
        raise RuntimeError("SavedMatchFailed was not accepted by the event bus")
    if not saved_match_store.mark_failed(record, reason, fields, saved_match_index.now_iso()):
        return False
    logger.warning(
        "Saved match rule failed",
        extra={
            "owner_ref": record.owner_ref,
            "tenant_id": record.tenant_id,
            "reason": reason,
            "fields": list(fields),
        },
    )
    return True
