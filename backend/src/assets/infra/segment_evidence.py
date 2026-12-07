"""Which entities a SEGMENT holds, and on what evidence (agent graph search).

``entity_links`` copies the ASSET's links onto every segment, so an entity filter narrows
moments only as far as "this programme mentions Calloway somewhere". A graph question such
as "where are Calloway and Ashby together" needs the moments themselves. This module works
out, per segment, which entities it holds and why:

``appearance``
    The entity is seen: an appearance lane row naming it (``payload.personId`` /
    ``payload.entityId(s)``), or a timed asset edge whose modality is visual
    (``image``, ``face``, ``lower_third``).
``speaker``
    The entity speaks: the segment's ``payload.speaker`` (a diarization label such as
    ``SPEAKER_04``) is attributed to a person by a ``has-participant`` edge carrying
    ``metadata.speakerId``. Labels are per asset; an attribution from an interview whose
    span contains the segment wins over one from elsewhere on the asset.
``mention``
    The segment's own text names the entity; or the segment covers a time-ranged entity
    (an interview, with ``metadata.startTime`` / ``endTime`` on the entity or on the
    asset's edge to it) that mentions it; or a
    timed asset edge (``firstMentionAt``, ``startTime``) falls inside the segment.

Coverage rule for ranges. A range-shaped fact (an interview span, a participant's first
to last appearance) attaches to the segments that REPRESENT it, meaning those covering at
least half of the range, not to every three-second cue inside it. A short range (at most
:data:`SHORT_RANGE_MS`) and a point attach to any segment they touch. This keeps
"the interview mentions Ashby" on the interview and chapter rows, and off each cue.

The DynamoDB layout read here is the one ``entity_links`` documents, with keys from
``shared_utilities.entity_keys``: the asset's and each entity's ``REL#`` link copies, each
entity's ``CORE`` row and its metadata aliases (``META#A#``, whose production values carry an
interview's ``startTime`` / ``endTime``). Reads are by key and prefix only. The matcher is
pure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from infra.entity_links import EntityLinks, _entities_table

from shared_utilities import entity_keys as ek

logger = Logger(child=True)

KIND_APPEARANCE = "appearance"
KIND_SPEAKER = "speaker"
KIND_MENTION = "mention"
EVIDENCE_KINDS = (KIND_APPEARANCE, KIND_SPEAKER, KIND_MENTION)

#: A range at most this long attaches to every segment it touches.
SHORT_RANGE_MS = 60_000
#: A segment represents a longer range when it covers at least this fraction of it.
COVERAGE_RATIO = 0.5
#: Entity types whose range, when only the asset's edge to them records it, makes a span.
SPAN_TYPES = frozenset({"interview", "story"})
#: Names shorter than this are not matched in text ("US", "UK" match too much).
MIN_NAME_LENGTH = 4

_VISUAL_MODALITIES = frozenset({"image", "face", "lower_third", "visual", "video"})
_VOICE_MODALITIES = frozenset({"voice", "audio", "speech"})
#: Payload keys holding prose a name can appear in.
_TEXT_KEYS = (
    "label",
    "text",
    "summary",
    "headline",
    "title",
    "description",
    "keyQuote",
    "quote",
    "transcript",
    "caption",
    "notes",
)
#: Payload keys naming an entity directly.
_ENTITY_ID_KEYS = ("personId", "entityId")
_ENTITY_IDS_KEYS = ("personIds", "entityIds")


def time_ms(raw: object) -> int | None:
    """Milliseconds from a number of seconds or ``[hh:]mm:ss[.mmm]``; ``None`` if unreadable.

    The same forms ``entities.domain.edge_time`` accepts (the services do not import one
    another): pipelines write timecode strings, DynamoDB returns numbers as ``Decimal``.
    """
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float, Decimal)):
        seconds = float(raw)
    elif isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        parts = text.split(":")
        try:
            if len(parts) == 1:
                seconds = float(text)
            elif len(parts) in (2, 3):
                values = [float(p) for p in parts]
                seconds = 0.0
                for value in values:
                    seconds = seconds * 60 + value
            else:
                return None
        except ValueError:
            return None
    else:
        return None
    if seconds != seconds or seconds < 0 or seconds == float("inf"):
        return None
    return int(round(seconds * 1000))


@dataclass(frozen=True)
class TimedFact:
    """An entity tied to a time range (``end_ms is None`` for a point)."""

    entity_id: str
    kind: str
    start_ms: int
    end_ms: int | None
    source: str


@dataclass(frozen=True)
class Span:
    """A time-ranged entity (an interview) and the entities it links to."""

    entity_id: str
    start_ms: int
    end_ms: int
    #: ``(entity_id, kind)`` reached by the span's outgoing edges.
    members: tuple[tuple[str, str], ...] = ()
    #: ``speaker label -> person id`` from the span's ``has-participant`` edges.
    speakers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class EvidenceContext:
    """Everything the matcher needs about one asset, read once per asset."""

    timed: tuple[TimedFact, ...] = ()
    spans: tuple[Span, ...] = ()
    #: Speaker attributions from edges on the asset itself, or from any span.
    speakers: tuple[tuple[str, str], ...] = ()
    #: ``(entity_id, (name, *aliases))`` matchable in segment text.
    names: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def name_pattern(self) -> tuple[re.Pattern[str] | None, dict[str, str]]:
        """One compiled alternation over every matchable name, and name -> entity id."""
        by_name: dict[str, str] = {}
        for entity_id, names in self.names:
            for name in names:
                key = name.strip().lower()
                if len(key) >= MIN_NAME_LENGTH:
                    by_name.setdefault(key, entity_id)
        if not by_name:
            return None, by_name
        # Longest first, so "Edmund Calloway" wins over a shorter overlapping alias.
        alternation = "|".join(re.escape(n) for n in sorted(by_name, key=len, reverse=True))
        return re.compile(rf"(?<!\w)(?:{alternation})(?!\w)", re.IGNORECASE), by_name


EMPTY_CONTEXT = EvidenceContext()


def _kind_for_edge(relationship_type: str, metadata: dict[str, Any]) -> str:
    modality = str(metadata.get("evidenceModality") or metadata.get("modality") or "").lower()
    if modality in _VISUAL_MODALITIES:
        return KIND_APPEARANCE
    if modality in _VOICE_MODALITIES:
        return KIND_SPEAKER
    if modality == "text" or relationship_type == "mentions":
        return KIND_MENTION
    if relationship_type == "has-participant":
        return KIND_APPEARANCE
    return KIND_MENTION


def _range_of(metadata: dict[str, Any]) -> tuple[int | None, int | None]:
    start = time_ms(metadata.get("startTime"))
    if start is None:
        start = time_ms(metadata.get("time"))
    if start is None:
        start = time_ms(metadata.get("firstMentionAt"))
    end = time_ms(metadata.get("endTime"))
    if start is not None and end is not None and end < start:
        end = None
    return start, end


def _person_tail_alias(name: str) -> str | None:
    """The last word of a multi-word person name ("Calloway" for "Edmund Calloway")."""
    words = name.split()
    if len(words) < 2:
        return None
    tail = words[-1].strip(".,")
    return tail if len(tail) >= MIN_NAME_LENGTH and tail[:1].isupper() else None


def evidence_context_for_asset(
    tenant_id: str, asset_id: str, links: EntityLinks
) -> EvidenceContext:
    """Read the asset's timed edges, its time-ranged entities and their edges.

    Bounded: one prefix query for the asset's edges, one batch read for the directly
    linked entities' rows, and one prefix query per time-ranged entity. Entities with no
    range cost nothing beyond the batch read.
    """
    table = _entities_table()
    if table is None or not links.direct:
        return EMPTY_CONTEXT
    known = set(links.all_ids)

    timed: list[TimedFact] = []
    speakers: dict[str, str] = {}
    projection = "relationship_type, target_id, target_type, metadata, direction"
    for row in _rel_rows(table, ek.asset_pk(tenant_id, asset_id), projection):
        target = str(row.get("target_id") or "")
        if not target or target not in known:
            continue
        rel_type = str(row.get("relationship_type") or "")
        metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        speaker = str(metadata.get("speakerId") or "")
        if speaker:
            speakers.setdefault(speaker, target)
        start, end = _range_of(metadata)
        if start is None:
            continue
        timed.append(
            TimedFact(target, _kind_for_edge(rel_type, metadata), start, end, f"asset:{rel_type}")
        )

    rows = _ranged_entities(table, tenant_id, links.direct_ids)
    # An interview or story whose time range is recorded on the asset's edge to it (the
    # `contains-interview` startTime/endTime) rather than on the entity is a span too:
    # otherwise its topics, participants and organisations never reach its moments.
    direct_types = dict(links.direct)
    for fact in timed:
        if (
            fact.end_ms is not None
            and fact.end_ms > fact.start_ms
            and direct_types.get(fact.entity_id) in SPAN_TYPES
        ):
            rows.setdefault(fact.entity_id, (fact.start_ms, fact.end_ms))
    spans: list[Span] = []
    for entity_id, (start, end) in sorted(rows.items()):
        members: list[tuple[str, str]] = []
        span_speakers: list[tuple[str, str]] = []
        for row in _rel_rows(table, ek.entity_pk(tenant_id, entity_id), projection):
            # The entity's own partition also holds the copies of links INTO it.
            if str(row.get("direction") or "outgoing") not in ("outgoing", "self"):
                continue
            target = str(row.get("target_id") or "")
            if not target or str(row.get("target_type") or "") == "asset":
                continue
            rel_type = str(row.get("relationship_type") or "")
            metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            members.append((target, _kind_for_edge(rel_type, metadata)))
            speaker = str(metadata.get("speakerId") or "")
            if speaker:
                span_speakers.append((speaker, target))
                speakers.setdefault(speaker, target)
        spans.append(
            Span(
                entity_id,
                start,
                end,
                tuple(sorted(set(members))),
                tuple(sorted(set(span_speakers))),
            )
        )

    names: list[tuple[str, tuple[str, ...]]] = []
    types = dict(links.direct) | {eid: t for eid, t, _ in links.related}
    for entity_id, entity_names in links.names:
        if types.get(entity_id) == "interview":
            continue  # an interview's "name" is a headline, not something a cue says
        extra = []
        if types.get(entity_id) == "person":
            extra = [a for n in entity_names if (a := _person_tail_alias(n))]
        names.append((entity_id, tuple(dict.fromkeys([*entity_names, *extra]))))

    return EvidenceContext(
        timed=tuple(sorted(timed, key=lambda f: (f.start_ms, f.entity_id, f.kind))),
        spans=tuple(spans),
        speakers=tuple(sorted(speakers.items())),
        names=tuple(names),
    )


def _rel_rows(table: Any, pk: str, projection: str) -> list[dict]:
    """Every link copy (``REL#``) in one partition, following pagination."""
    kwargs: dict[str, Any] = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(ek.REL),
        "ProjectionExpression": projection,
    }
    items: list[dict] = []
    while True:
        response = table.query(**kwargs)
        items.extend(response.get("Items", []))
        last_key = response.get("LastEvaluatedKey")
        if not last_key:
            return items
        kwargs["ExclusiveStartKey"] = last_key


def _range_from_metadata(values: dict[str, Any]) -> tuple[int | None, int | None]:
    """``startTime`` / ``endTime`` from an entity's ``{namespace: value}`` metadata.

    materialize-entity-graph writes them as top-level keys (``metadataPaths``), which the
    per-namespace layout stores as namespaces of their own; a schema-shaped namespace
    holding both is read too.
    """
    candidates = [values, *(v for v in values.values() if isinstance(v, dict))]
    for candidate in candidates:
        begin = time_ms(candidate.get("startTime"))
        end = time_ms(candidate.get("endTime"))
        if begin is not None and end is not None:
            return begin, end
    return None, None


def _ranged_entities(
    table: Any, tenant_id: str, entity_ids: list[str]
) -> dict[str, tuple[int, int]]:
    """``{entity_id: (start_ms, end_ms)}`` for the directly linked entities with a range.

    One batch read of the ``CORE`` rows drops deleted and purging entities; each remaining
    entity's metadata aliases are one prefix query.
    """
    live: list[str] = []
    for start in range(0, len(entity_ids), 100):
        chunk = entity_ids[start : start + 100]
        response = table.meta.client.batch_get_item(
            RequestItems={
                table.name: {
                    "Keys": [{"PK": ek.entity_pk(tenant_id, eid), "SK": ek.CORE} for eid in chunk],
                    "ProjectionExpression": "PK, #s",
                    "ExpressionAttributeNames": {"#s": "status"},
                }
            }
        )
        for item in response.get("Responses", {}).get(table.name, []):
            if str(item.get("status") or "") in ("deleted", "purging"):
                continue
            eid = ek.entity_id_from_pk(str(item.get("PK", "")))
            if eid:
                live.append(eid)
    out: dict[str, tuple[int, int]] = {}
    for eid in sorted(live):
        values: dict[str, Any] = {}
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(ek.entity_pk(tenant_id, eid))
            & Key("SK").begins_with(ek.META_ALIAS),
            "ProjectionExpression": "#ns, production_value",
            "ExpressionAttributeNames": {"#ns": "namespace"},
        }
        while True:
            response = table.query(**kwargs)
            for row in response.get("Items", []):
                if row.get("namespace") and "production_value" in row:
                    values[str(row["namespace"])] = row["production_value"]
            if not response.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]
        begin, end = _range_from_metadata(values)
        if begin is not None and end is not None and end > begin:
            out[eid] = (begin, end)
    return out


def _attaches(seg_start: int, seg_end: int, start: int, end: int | None) -> bool:
    """Whether a point or range attaches to the segment, per the coverage rule."""
    if end is None:
        return seg_start <= start <= seg_end
    overlap = min(seg_end, end) - max(seg_start, start)
    if overlap < 0 or (overlap == 0 and seg_end > seg_start):
        return False
    length = end - start
    if length <= SHORT_RANGE_MS:
        return True
    return overlap >= COVERAGE_RATIO * length


def _text_of(payload: dict[str, Any]) -> str:
    return " \n ".join(str(payload[key]) for key in _TEXT_KEYS if isinstance(payload.get(key), str))


def segment_evidence(
    *,
    start_ms: int | None,
    end_ms: int | None,
    payload: dict[str, Any],
    namespace: str,
    context: EvidenceContext,
    name_pattern: tuple[re.Pattern[str] | None, dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """The segment's evidence rows ``{entityId, kind, source}``, sorted and de-duplicated.

    ``name_pattern`` is ``context.name_pattern()``; pass it when matching many segments
    of one asset so the alternation is compiled once.
    """
    found: dict[tuple[str, str], str] = {}

    def add(entity_id: str, kind: str, source: str) -> None:
        if entity_id:
            found.setdefault((entity_id, kind), source)

    for key in _ENTITY_ID_KEYS:
        value = payload.get(key)
        if isinstance(value, str):
            add(value, KIND_APPEARANCE, f"segment:{namespace}")
    for key in _ENTITY_IDS_KEYS:
        values = payload.get(key)
        if isinstance(values, list):
            for value in values:
                if isinstance(value, str):
                    add(value, KIND_APPEARANCE, f"segment:{namespace}")

    has_time = start_ms is not None and end_ms is not None
    seg_start = int(start_ms or 0)
    seg_end = int(end_ms if end_ms is not None else seg_start)
    midpoint = (seg_start + seg_end) // 2

    speaker = payload.get("speaker")
    if isinstance(speaker, str) and speaker:
        person = None
        if has_time:
            for span in context.spans:
                if span.start_ms <= midpoint <= span.end_ms:
                    person = dict(span.speakers).get(speaker)
                    if person:
                        add(person, KIND_SPEAKER, f"speaker:{speaker}@{span.entity_id}")
                        break
        if not person:
            person = dict(context.speakers).get(speaker)
            if person:
                add(person, KIND_SPEAKER, f"speaker:{speaker}")

    if has_time:
        for fact in context.timed:
            if _attaches(seg_start, seg_end, fact.start_ms, fact.end_ms):
                add(fact.entity_id, fact.kind, fact.source)
        for span in context.spans:
            if _attaches(seg_start, seg_end, span.start_ms, span.end_ms):
                add(span.entity_id, KIND_MENTION, f"span:{span.entity_id}")
                for member, kind in span.members:
                    add(member, kind, f"span:{span.entity_id}")

    pattern, by_name = name_pattern if name_pattern is not None else context.name_pattern()
    if pattern is not None:
        text = _text_of(payload)
        if text:
            for match in pattern.finditer(text):
                entity_id = by_name.get(match.group(0).lower())
                if entity_id:
                    add(entity_id, KIND_MENTION, "text")

    return [
        {"entityId": entity_id, "kind": kind, "source": source}
        for (entity_id, kind), source in sorted(found.items())
    ]


def evidence_fields(evidence: list[dict[str, str]]) -> dict[str, Any]:
    """The segment document fields for an evidence list."""
    return {
        "segment_entity_ids": sorted({row["entityId"] for row in evidence}),
        "segment_entity_evidence": sorted({f"{row['kind']}:{row['entityId']}" for row in evidence}),
        "segment_entity_evidence_detail": evidence,
    }


__all__ = [
    "COVERAGE_RATIO",
    "EMPTY_CONTEXT",
    "EVIDENCE_KINDS",
    "EvidenceContext",
    "SHORT_RANGE_MS",
    "Span",
    "TimedFact",
    "evidence_context_for_asset",
    "evidence_fields",
    "segment_evidence",
    "time_ms",
]
