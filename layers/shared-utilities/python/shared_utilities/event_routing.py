"""Which events can only be consumed from the CLASSIC app bus.


Every first-party publisher sends to the EventsV2 bus, and one V2 → classic
bridge forwards each V2 event to the classic bus. Nothing forwards the other way.
So a consumer may move to a V2 subscriber only if **no** producer of the events it
matches still publishes to the classic bus. Otherwise those events never reach V2
and the consumer silently stops receiving them.

The producers that still publish classic are listed in :data:`CLASSIC_PRODUCERS`,
each with the reason. Every first-party publisher, node middleware, extension
(connectors, nodes) and generated state machine publishes to EventsV2 where the
deployment has it; what remains is satellite traffic.
:func:`may_match_classic_produced` answers, for one event pattern, whether it
could match any of their events. It is conservative: a
pattern operator it does not model (``anything-but``, ``wildcard`` …) counts as
"may match", which keeps that consumer classic. Being wrong in that direction
costs nothing; the bridge still delivers every event to a classic rule.

This module is dependency-free and is copied byte for byte to
``infra/constants/_event_routing.py``, so CDK (deploy-time consumers) and the
pipelines provisioner (runtime trigger routes) decide the same way. A test fails
if the two copies differ.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CLASSIC_PRODUCERS",
    "SATELLITE_FORWARDED_TYPES",
    "ClassicProducer",
    "classic_reasons",
    "iter_classic_detail_types",
    "may_match_classic_produced",
]


@dataclass(frozen=True)
class ClassicProducer:
    """One family of events that is published to the classic bus only.

    Attributes:
        source: The event ``source``; ``None`` for any source.
        source_is_prefix: ``source`` is a prefix (``aws.``), not an exact value.
        detail_types: The detail types it publishes; ``None`` for any.
        except_types: With ``detail_types=None``, types under this source that
            this producer never publishes (they come from a V2 publisher).
        why: Who publishes classic, and why it cannot move yet.
    """

    source: str | None
    detail_types: frozenset[str] | None
    why: str
    source_is_prefix: bool = False
    except_types: frozenset[str] = frozenset()


#: Detail types a satellite Region forwards to the primary classic bus
#: (``config/workers/satellite_manager/provision.py`` FORWARDING_EVENT_PATTERNS).
SATELLITE_FORWARDED_TYPES = frozenset(
    {
        "AssetRestoreCompleted",
        "ConnectorHealthCheck",
        "ConnectorHealthCheckFailed",
        "ObjectIngested",
        "PipelineExecutionCompleted",
        "PipelineExecutionFailed",
        "PipelineExecutionStarted",
    }
)

CLASSIC_PRODUCERS: tuple[ClassicProducer, ...] = (
    ClassicProducer(
        source="aws.",
        source_is_prefix=True,
        detail_types=None,
        why=(
            "AWS service events reach the app bus only when a satellite Region forwards "
            "them. Primary-Region ones reach the EventsV2 bus through its "
            "event sources, and their consumers use aws_service_rule, not the app bus."
        ),
    ),
    # Satellite Regions forward their connector and pipeline events to the primary
    # classic bus (FORWARDING_EVENT_PATTERNS in satellite_manager).
    ClassicProducer(
        source="media-lake.connectors",
        detail_types=SATELLITE_FORWARDED_TYPES
        - {"PipelineExecutionStarted", "PipelineExecutionCompleted", "PipelineExecutionFailed"},
        why="Satellite connectors forward these to the primary classic bus.",
    ),
    ClassicProducer(
        source="media-lake.pipelines",
        detail_types=SATELLITE_FORWARDED_TYPES
        & {"PipelineExecutionStarted", "PipelineExecutionCompleted", "PipelineExecutionFailed"},
        why="Satellite pipelines forward these to the primary classic bus.",
    ),
)


def _items(value: Any) -> list[Any] | None:
    """A pattern field as a list, ``None`` when the field is absent (matches all)."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _source_overlaps(items: list[Any] | None, producer: ClassicProducer) -> bool:
    if items is None or producer.source is None:
        return True
    p = producer.source
    for item in items:
        if isinstance(item, str):
            if item.startswith(p) if producer.source_is_prefix else item == p:
                return True
        elif (
            isinstance(item, Mapping)
            and set(item) == {"prefix"}
            and isinstance(item["prefix"], str)
        ):
            q = item["prefix"]
            if p.startswith(q) or (producer.source_is_prefix and q.startswith(p)):
                return True
        else:
            return True  # an operator not modelled here: assume it may match
    return False


def _type_overlaps(items: list[Any] | None, producer: ClassicProducer) -> bool:
    if items is None:
        return True
    for item in items:
        if not isinstance(item, str):
            return True  # an operator not modelled here: assume it may match
        if producer.detail_types is None:
            if item not in producer.except_types:
                return True
        elif item in producer.detail_types:
            return True
    return False


def may_match_classic_produced(pattern: Mapping[str, Any]) -> bool:
    """Whether ``pattern`` could match an event that only reaches the classic bus.

    ``pattern`` is an EventBridge event pattern for ``PutEvents`` traffic (the
    classic rule shape, also a V2 ``DATA`` filter). ``True`` means its consumer
    must stay a classic rule.
    """
    sources = _items(pattern.get("source"))
    types = _items(pattern.get("detail-type"))
    return any(
        _source_overlaps(sources, producer) and _type_overlaps(types, producer)
        for producer in CLASSIC_PRODUCERS
    )


def classic_reasons(pattern: Mapping[str, Any]) -> list[str]:
    """The ``why`` of every classic producer ``pattern`` may match (for messages)."""
    sources = _items(pattern.get("source"))
    types = _items(pattern.get("detail-type"))
    return [
        p.why
        for p in CLASSIC_PRODUCERS
        if _source_overlaps(sources, p) and _type_overlaps(types, p)
    ]


def iter_classic_detail_types() -> Iterable[str]:
    """Every explicitly listed classic-produced detail type (for guardrails)."""
    for producer in CLASSIC_PRODUCERS:
        yield from producer.detail_types or ()
