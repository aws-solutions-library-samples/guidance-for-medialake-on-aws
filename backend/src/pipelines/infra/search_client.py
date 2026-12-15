"""OpenSearch search client for pipeline and execution queries.

Provides ``PipelineSearchClient`` with mandatory tenant isolation,
full-text search, filters, cursor-based pagination, and configurable sort.
Document mappers translate between domain models and OpenSearch documents.

"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field
from typing import Any

from aws_lambda_powertools import Logger

# Canonical schemas live in the dependency-free ``search_mappings`` module —
# the SAME file CDK loads at synth time (via infra/constants), so the
# deploy-time provisioner and this runtime client can never drift apart.
# Legacy underscore aliases are kept because the indexer reindex self-heals
# import them from here.
from domain.trigger_provisioner import TRIGGER_NODE_TYPES
from infra.playback_mappings import STATE_READ_ALIAS
from infra.search_mappings import (
    INDEX_PIPELINES,
    TEMPLATE_PIPELINES,
)
from infra.search_mappings import (
    PIPELINES_MAPPING as _PIPELINES_MAPPING,
)
from infra.search_mappings import (
    index_template_body as _index_template_body,
)
from opensearchpy.exceptions import OpenSearchException

logger = Logger(child=True)


def _is_already_exists(exc: OpenSearchException) -> bool:
    """True when the error is the benign concurrent-creation race."""
    return "resource_already_exists_exception" in str(getattr(exc, "error", "") or str(exc))


def ensure_index_mappings(client: Any | None = None) -> None:
    """Converge the pipeline indexes onto their explicit mappings.

    Called by the indexer workers on cold start. Three layers of defence,
    each independently sufficient for its failure mode:

    1. **Composable index templates** — so ANY index creation path (including
       OpenSearch auto-create from a plain document write, e.g. a warm Lambda
       container writing right after an index was deleted) picks up the
       explicit mapping instead of dynamic-mapping every field as ``text``.
    2. **Create-if-missing** with the explicit mapping body.
    3. **put_mapping convergence** when the index already exists — heals a
       bare index created without a mapping body (the SearchPlatform
       provisioner creates ``{"name": ...}``-only indices at deploy time).
       ``put_mapping`` adds unmapped fields; on an index already poisoned by
       dynamic mapping it returns a conflict, which is logged loudly with the
       reindex runbook rather than swallowed.

    Failures are logged at ERROR but never raised: the indexers must keep
    draining their streams even if schema convergence is degraded, and every
    subsequent cold start retries convergence.

    Args:
        client: Optional pre-built OpenSearch client. If None, uses the
            default ``_get_client()`` loader.
    """
    os_client = client or _get_client()

    # Only the pipelines index converges here. Execution search now reads the
    # Playback STATE alias (strict-mapped, provisioned + templated by the
    # SearchPlatform provisioner from playback_mappings.py); the legacy
    # ml-pipeline-executions index, its indexer, and its reindex self-heal are
    # deleted (no compatibility branch).
    for index_name, template_name, mapping in [
        (INDEX_PIPELINES, TEMPLATE_PIPELINES, _PIPELINES_MAPPING),
    ]:
        # Layer 1: index template so future creations (any path) get the schema.
        try:
            os_client.indices.put_index_template(
                name=template_name,
                body=_index_template_body(index_name, mapping),
            )
        except OpenSearchException:
            # Non-fatal (layers 2/3 still converge the live index) but LOUD:
            # a silent failure here leaves the index dynamic-mapped.
            logger.exception(
                "Failed to put index template — auto-created indexes will be "
                "dynamic-mapped until this succeeds (FGAC role may lack "
                "indices:admin/index_template/put cluster permission)",
                extra={"index": index_name},
            )

        # Layers 2+3: create with mapping, or converge an existing index.
        try:
            if not os_client.indices.exists(index=index_name):
                os_client.indices.create(index=index_name, body=mapping)
                logger.info("Created index with explicit mapping", extra={"index": index_name})
            else:
                # Adds any not-yet-mapped fields (no-op when already correct).
                # A bare provisioner-created index gets the full schema here
                # BEFORE the first document write can dynamic-map it.
                os_client.indices.put_mapping(
                    index=index_name,
                    body={
                        "dynamic_templates": mapping["mappings"]["dynamic_templates"],
                        "properties": mapping["mappings"]["properties"],
                    },
                )
        except OpenSearchException as exc:
            if _is_already_exists(exc):
                logger.debug("Index created by concurrent invocation", extra={"index": index_name})
            else:
                # Includes put_mapping conflicts on a drifted (dynamic-mapped)
                # index — mapping types are immutable, so only a rebuild heals it.
                logger.exception(
                    "Index mapping convergence failed — if this is a mapper "
                    'conflict, the index has drifted: invoke {"action": '
                    '"reindex"} on the owning search indexer to rebuild it',
                    extra={"index": index_name},
                )


# ---------------------------------------------------------------------------
# Structured error for OpenSearch unavailability
# ---------------------------------------------------------------------------

SEARCH_UNAVAILABLE = {
    "error": "SEARCH_UNAVAILABLE",
    "message": "Search service is temporarily unavailable. Please retry.",
    "retryable": True,
}


def _next_cursor(hits: list[dict[str, Any]], limit: int) -> str | None:
    """Encode the search_after cursor for the NEXT page, or None at the end.

    A cursor is minted only when the page came back FULL. Minting one for any
    non-empty page told the client another page existed on the very last page,
    so a caller (and the grid's "Load more") always made one extra request that
    returned zero items — found live on the executions list.
    """
    if not hits or len(hits) < limit:
        return None
    return base64.b64encode(json.dumps(hits[-1]["sort"]).encode()).decode()


def _decode_cursor(cursor: str, expected_len: int) -> list[Any] | None:
    """Decode a ``search_after`` cursor, or None if it cannot be used.

    A cursor is only meaningful against the sort that minted it: it is the previous
    page's sort values, positionally. So a cursor is REJECTED (and the caller starts
    from page one) when it is malformed, or when its length no longer matches the
    number of sort clauses. Length is what catches a cursor minted before the sort
    chain changed — including across a deploy that adds a tiebreaker, where feeding
    a 1-value cursor to a 3-clause sort would make OpenSearch reject the whole
    search. Returning None degrades that to a re-read of the first page instead of
    a 500.

    A sort CHANGE already resets pagination on the client (the sort is part of the
    query key), so this only has to cover cursors that outlive their sort.
    """
    try:
        values = json.loads(base64.b64decode(cursor).decode())
    except (ValueError, binascii.Error, UnicodeDecodeError):
        logger.warning("Discarding unreadable pagination cursor")
        return None
    if not isinstance(values, list) or len(values) != expected_len:
        logger.warning(
            "Discarding pagination cursor minted against a different sort",
            extra={
                "cursor_len": len(values) if isinstance(values, list) else None,
                "expected_len": expected_len,
            },
        )
        return None
    return values


class SearchUnavailableError(Exception):
    """Raised when OpenSearch is unreachable."""

    def __init__(self) -> None:
        super().__init__(SEARCH_UNAVAILABLE["message"])
        self.response = SEARCH_UNAVAILABLE


# ---------------------------------------------------------------------------
# Filter dataclasses
# ---------------------------------------------------------------------------


@dataclass
class PipelineFilters:
    """Filters for pipeline search queries."""

    status: str | None = None
    active: bool | None = None
    team_id: str | None = None
    project_id: str | None = None
    # Narrow the list to pipelines carrying this governance tag.
    tag: str | None = None
    # Trigger kinds, comma-separated (`schedule-trigger,manual-trigger`). MULTI-value
    # (emits `terms`, so the values OR) because the control in front of it is a
    # multi-select, and a single-value filter behind a multi-select silently drops
    # every selection past the first — the same reasoning ExecutionFilters documents
    # for its own multi-value axes.
    trigger_types: str | None = None
    # "Which pipelines use this preset?" — the reverse of the preset lineage
    # the nodes service records forward.
    #
    # SINGLE-valued, unlike `trigger_types`, and that is the shape of the question:
    # the caller is looking at ONE preset (its detail drawer, or a deprecation
    # decision about it) and asking what depends on it. A multi-value form would
    # return a merged list whose rows do not say which preset each came from, which
    # is the failure `ExecutionFilters.pipeline_id` documents for the same reason.
    #
    # The value is the exact `presetId@origin` pair the projection stores.
    uses_preset: str | None = None


@dataclass
class ExecutionFilters:
    """Filters for execution search queries.

    ``status``, ``pipeline_id``, ``trigger_source`` and ``environment_slug`` are
    multi-value: any of the listed values matches (OR). They emit ``terms``; the rest
    emit ``term``.

    That split is a DECISION per filter, not an oversight, because a single-value
    filter behind a multi-select silently drops every selection past the first:

    * ``status`` — the Executions Hub and the dashboard Workflow Status widget both
      expose a multi-select.
    * ``pipeline_id`` — the Hub's pipeline filter is a multi-select, because "compare
      these two pipelines' runs" is the reason to filter by pipeline at all.
      This USED to be single-value, on the argument that its only caller was the
      "executions of THIS pipeline" lens and that widening it would "invite a UI that
      mixes runs from several pipelines into one list whose rows do not say which
      pipeline they came from". The second half of that is no longer true: the Hub
      list renders a Pipeline column (``execution-columns.tsx``), so a mixed list
      does say. The single-pipeline lenses (``usePipelineExecutions``, the Runs dock)
      are unaffected — they pass one id, which is now a one-element ``terms``.
    * ``trigger_source`` — "show me the scheduled AND the manual runs" is the ask
      this facet exists for, and the value space is a small enumerable set of
      ``{source}/{detail-type}`` keys.
    * ``environment_slug`` — comparing two environments side by side is the reason
      to filter by environment at all; narrowing to exactly one is the degenerate
      case.
    * ``run_group_id`` stays SINGLE: a bin launch's group is one group by
      construction, so there is no multi-select in front of it to drop selections
      from.
    * ``start_time_from`` / ``start_time_to`` are range bounds, not a set.
    """

    status: list[str] | None = None
    # Multi-value — see the class docstring for why this was widened from a single id.
    # One exact incarnation of a pipeline: what a pipeline's own canvas lists.
    pipeline_id: list[str] | None = None
    # Multi-value. Pipelines as a reader knows them: lineage ids
    # (``domain.pipeline_lineage``), so a default pipeline that was installed again
    # is still one pipeline. This is the axis the pipeline filter offers.
    pipeline: list[str] | None = None
    # ISO-8601 strings in practice, not epochs: every caller is the list/facets route,
    # which forwards `startTimeAfter`/`startTimeBefore` straight off the query string.
    # `int` is accepted because OpenSearch takes either for a `date` field, and the
    # annotation said `int` alone while every real call passed a string — a reader
    # checking the type would have concluded the route was wrong rather than the hint.
    start_time_from: int | str | None = None
    start_time_to: int | str | None = None
    # Narrow by what started the run and which environment/alias it ran under.
    trigger_source: list[str] | None = None
    environment_slug: list[str] | None = None
    # Narrow to one bin launch's executions ("filter by group").
    run_group_id: str | None = None
    # One Publish Event per Item step's announcement (fan-out-events): the runs it
    # started, across that step's retries. SINGLE, like ``run_group_id``.
    fan_out_group_id: str | None = None
    # Correlation view (news-persona decomposition, E-2): every run in one story, and
    # the runs one execution directly caused. SINGLE, like ``run_group_id`` — a
    # correlation is one story by construction, so nothing multi-selects it.
    correlation_id: str | None = None
    cause_execution_id: str | None = None
    root_execution_id: str | None = None

    def __post_init__(self) -> None:
        """Wrap a bare string passed to a multi-value field.

        A ``str`` is iterable, so ``{"terms": {"pipeline_id": list("pipe-1")}}`` would
        filter on the CHARACTERS ``["p", "i", "p", ...]`` — a query that matches
        nothing and reads as "this pipeline has never run" rather than as a type
        error. ``pipeline_id`` accepted a bare string for its whole life before it was
        widened, so that is a realistic call, not a hypothetical one; the guard covers
        every multi-value field so the same mistake cannot land on the others either.
        """
        for name in ("status", "pipeline_id", "pipeline", "trigger_source", "environment_slug"):
            value = getattr(self, name)
            if isinstance(value, str):
                setattr(self, name, [value])


# ---------------------------------------------------------------------------
# Summary dataclasses — lightweight projections returned by search
# ---------------------------------------------------------------------------


@dataclass
class PipelineSummary:
    """Lightweight pipeline projection returned by search queries."""

    pipeline_id: str
    tenant_id: str
    name: str
    description: str
    status: str
    active: bool
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None
    team_id: str | None = None
    project_id: str | None = None
    owner_id: str | None = None
    node_count: int = 0
    trigger_count: int = 0
    # The distinct trigger node types the pipeline contains, e.g.
    # ["connector-ingest-trigger", "schedule-trigger"] — surfaced so the list UI
    # can show WHAT triggers a pipeline, not just how many. Empty for any document
    # indexed before the field existed, until a re-save or a reindex backfills it.
    trigger_types: list[str] = field(default_factory=list)
    # The ``nodeType@version`` pairs the pipeline pins, e.g.
    # ["transcribe@1.0.0"] — surfaced so the list UI can ask the nodes service
    # whether any of them has a newer version without pulling the whole
    # `configuration` into a list payload. Same degrade-to-empty contract as
    # `trigger_types`: absent on documents indexed before the field existed.
    node_versions: list[str] = field(default_factory=list)
    # The presets this pipeline's nodes were configured from, as
    # ``presetId@origin`` pairs (e.g. ["archive-4k-hevc@system"]) — preset lineage,
    # surfaced so "which pipelines use this preset?" is answerable from the LIST
    # rather than by reading every pipeline's `configuration`.
    #
    # Origin is part of the key because a preset id is unique only within an
    # origin: a tenant copy and the system preset it came from share an id, and
    # collapsing them would credit one preset's usage to the other. Same
    # degrade-to-empty contract as the two fields above.
    uses_presets: list[str] = field(default_factory=list)
    current_version: int = 1
    source_template_id: str | None = None
    # Governance tags — surfaced so the list UI can render/filter.
    tags: list[str] = field(default_factory=list)


@dataclass
class ExecutionSummary:
    """Lightweight execution projection returned by search queries."""

    execution_id: str
    tenant_id: str
    pipeline_id: str
    pipeline_name: str
    status: str
    # What the pipeline is across re-installs; what the pipeline filter sends.
    pipeline_lineage_id: str = ""
    start_time: int = 0
    end_time: int | None = None
    duration_seconds: int | None = None
    error_type: str | None = None
    trigger_source: str | None = None
    pipeline_version: int | None = None
    environment_slug: str | None = None
    # Subject/produced assets the run touched — surfaced so the hub
    # can show an Assets column linking each run to its assets.
    involved_assets: list[str] = field(default_factory=list)
    # Run-group membership (bin launch) — filter facet + group rollups.
    run_group_id: str | None = None
    fan_out_group_id: str | None = None
    # Name of the file the run worked on — what tells one pipeline's runs apart in
    # a list. Absent on runs recorded before it was kept.
    subject_name: str | None = None
    # Why a failed run failed, as the run itself recorded it, so a list row can say
    # so without a per-row read. Already in the state document; it was not returned.
    error_message: str | None = None
    # Playback: the projection-level status category and the
    # reconciler-owned coverage verdict — surfaced so the dashboard widget,
    # asset detail, and asset bin can render coverage without a per-row read.
    status_category: str | None = None
    playback: dict | None = None
    # Correlation view: the story a run belongs to and the edge that started
    # it. ``cause_resolution`` is the projector's three-valued verdict; a list row
    # therefore carries enough for a graph to be drawn WITHOUT a per-row read and
    # without guessing an edge from adjacency.
    correlation_id: str | None = None
    correlation_quality: str | None = None
    trigger_event_id: str | None = None
    trigger_detail_type: str | None = None
    cause_node_run_id: str | None = None
    cause_execution_id: str | None = None
    cause_resolution: str | None = None
    trigger_depth: int | None = None
    root_execution_id: str | None = None
    parent_execution_id: str | None = None


@dataclass
class FacetValue:
    """One selectable option on a facet axis, with how many runs carry it.

    ``value`` is what goes back on the wire as a filter; ``label`` is only for
    display and may be ``None`` when the value is already its own label (a status,
    a trigger source). The two are separate because a pipeline's filterable identity
    is its id while the thing worth showing a human is its name.
    """

    value: str
    count: int
    label: str | None = None


@dataclass
class ExecutionFacet:
    """One axis's option list.

    ``axis`` is carried as a FIELD rather than as a dict key on purpose: the API
    response boundary camelCases dict keys, so an axis used as a key would answer a
    ``?trigger_source=`` query with a ``triggerSource`` group and the client would
    silently find no options for the axis it asked about.

    ``truncated`` says the bucket cap was hit and values are missing, so the UI can
    admit the list is partial instead of presenting it as the complete set.
    """

    axis: str
    values: list[FacetValue]
    truncated: bool = False


# ---------------------------------------------------------------------------
# Document mappers
# ---------------------------------------------------------------------------


class PipelineDocumentMapper:
    """Maps between Pipeline domain objects and OpenSearch documents."""

    @staticmethod
    def to_document(pipeline: Any) -> dict:
        """Map a Pipeline domain object to an OpenSearch document.

        The document ``_id`` should be set to ``pipeline.pipeline_id`` by the
        caller (indexer).  This method returns the document body only.

        NOTE: nothing in production calls this. The live ``ml-pipelines`` writer is
        ``workers/pipelines_search_indexer._to_pipeline_document``, which maps the
        raw DynamoDB image instead. Kept in step with it deliberately — the two
        must agree, and a divergence here is the early warning that they have
        drifted.
        """
        nodes = list(pipeline.configuration.nodes) if pipeline.configuration else []
        trigger_types = sorted(
            {
                str(n.node_type)
                for n in nodes
                # Same predicate as the indexer and the deploy worker: `category`
                # alone is wrong for canvas-authored pipelines, which serialize
                # their trigger as `flow`.
                if (str(n.node_type) in TRIGGER_NODE_TYPES or str(n.category) == "trigger")
                and getattr(n, "node_type", None)
            }
        )
        return {
            "pipeline_id": pipeline.pipeline_id,
            "tenant_id": pipeline.tenant_id,
            "name": pipeline.name,
            "description": pipeline.description,
            "status": str(pipeline.status),
            "active": pipeline.active,
            "created_by": pipeline.created_by,
            "team_id": pipeline.team_id,
            "project_id": pipeline.project_id,
            "owner_id": pipeline.owner_id,
            "tags": list(pipeline.tags or []),
            "node_count": len(nodes),
            "node_versions": sorted(
                {
                    f"{n.node_type}@{n.version}"
                    for n in nodes
                    if getattr(n, "node_type", None) and getattr(n, "version", None)
                }
            ),
            "trigger_count": len(trigger_types),
            "trigger_types": trigger_types,
            # The distinct presets the pipeline's nodes were configured from
            # (preset lineage). A COMPACT projection for the same reason
            # `node_versions` is one: "which pipelines use this preset?" is a
            # list-level question, and answering it by reading every pipeline's
            # `configuration` is a per-row full read.
            #
            # Keyed `presetId@origin` rather than the bare id because a preset id
            # is only unique WITHIN an origin — a tenant may hold a copy of
            # `web-proxy-720p` alongside the system preset of the same id, and
            # collapsing them would credit one preset's usage to the other.
            "uses_presets": sorted(
                {
                    f"{n.source_preset_id}@{n.source_preset_origin or 'unknown'}"
                    for n in nodes
                    if getattr(n, "source_preset_id", None)
                }
            ),
            "current_version": pipeline.current_version,
            "source_template_id": pipeline.source_template_id,
            "created_at": pipeline.created_at,
            "updated_at": pipeline.updated_at,
        }

    @staticmethod
    def from_document(doc: dict) -> PipelineSummary:
        """Map an OpenSearch hit ``_source`` dict to a ``PipelineSummary``."""
        return PipelineSummary(
            pipeline_id=doc.get("pipeline_id", ""),
            tenant_id=doc.get("tenant_id", ""),
            name=doc.get("name", ""),
            description=doc.get("description", ""),
            status=doc.get("status", ""),
            active=doc.get("active", False),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
            created_by=doc.get("created_by"),
            team_id=doc.get("team_id"),
            project_id=doc.get("project_id"),
            owner_id=doc.get("owner_id"),
            node_count=doc.get("node_count", 0),
            trigger_count=doc.get("trigger_count", 0),
            # Absent on every document indexed before the field existed, so it must
            # degrade to empty rather than raise — those rows read as "no triggers
            # known" until a re-save or a reindex backfills them.
            trigger_types=list(doc.get("trigger_types", []) or []),
            # Same must-degrade-to-empty rule: a document indexed before this field
            # existed reads as "no node versions known", which the list renders as
            # no node-update chip rather than a wrong one.
            node_versions=list(doc.get("node_versions", []) or []),
            # Same degrade-to-empty contract as the two above, and it is a LIVE
            # concern rather than a historical one: the indexer and this API are
            # separate deployables, so a document written by an indexer that predates
            # the field is a normal steady state until the stream or a reindex
            # revisits it. Reading as "no presets known" is the safe direction —
            # "used by" undercounts visibly instead of attributing usage to the wrong
            # preset.
            uses_presets=list(doc.get("uses_presets", []) or []),
            current_version=doc.get("current_version", 1),
            source_template_id=doc.get("source_template_id"),
            tags=list(doc.get("tags", []) or []),
        )


class ExecutionDocumentMapper:
    """Maps Playback state documents to ``ExecutionSummary`` results.

    Write-side mapping is gone with the legacy indexer: state documents are
    produced by the Execution Stream Dispatcher
    (``domain/playback_state.build_state_document``) and read here.
    """

    @staticmethod
    def from_document(doc: dict) -> ExecutionSummary:
        """Map an OpenSearch hit ``_source`` dict to an ``ExecutionSummary``."""
        return ExecutionSummary(
            execution_id=doc.get("execution_id", ""),
            tenant_id=doc.get("tenant_id", ""),
            pipeline_id=doc.get("pipeline_id", ""),
            pipeline_name=doc.get("pipeline_name", ""),
            pipeline_lineage_id=doc.get("pipeline_lineage_id") or doc.get("pipeline_id", ""),
            status=doc.get("status", ""),
            start_time=doc.get("start_time", 0),
            end_time=doc.get("end_time"),
            duration_seconds=doc.get("duration_seconds"),
            error_type=doc.get("error_type"),
            trigger_source=doc.get("trigger_source"),
            pipeline_version=doc.get("pipeline_version"),
            environment_slug=doc.get("environment_slug"),
            involved_assets=list(doc.get("involved_assets", []) or []),
            run_group_id=doc.get("run_group_id"),
            fan_out_group_id=doc.get("fan_out_group_id"),
            subject_name=doc.get("subject_name"),
            error_message=doc.get("error_message"),
            status_category=doc.get("status_category"),
            playback=doc.get("playback"),
            correlation_id=doc.get("correlation_id"),
            correlation_quality=doc.get("correlation_quality"),
            trigger_event_id=doc.get("trigger_event_id"),
            trigger_detail_type=doc.get("trigger_detail_type"),
            cause_node_run_id=doc.get("cause_node_run_id"),
            cause_execution_id=doc.get("cause_execution_id"),
            # Absent on documents projected before E-1: report "none" rather than
            # leaving a reader to infer an edge from a missing field.
            cause_resolution=doc.get("cause_resolution") or "none",
            trigger_depth=(
                int(doc["trigger_depth"]) if doc.get("trigger_depth") is not None else None
            ),
            root_execution_id=doc.get("root_execution_id"),
            parent_execution_id=doc.get("parent_execution_id"),
        )


# ---------------------------------------------------------------------------
# Lazy client loader (same pattern as audit/infra/search_gateway.py)
# ---------------------------------------------------------------------------


def _get_client():
    from opensearch_client import get_client

    return get_client()


# ---------------------------------------------------------------------------
# Search client
# ---------------------------------------------------------------------------

_VALID_SORT_ORDERS = {"asc", "desc"}

# Sortable field -> (OpenSearch sort field, unmapped_type).
#
# The mapping type is not cosmetic: with explicit index mappings a wrong
# `unmapped_type` is an OpenSearch error, not a silently-odd order. `name` and
# `pipeline_name` are the `text` fields we sort on, so each sorts on its `.keyword`
# sub-field; everything else is a plain keyword/date/long in the explicit mapping and
# sorts bare (see playback_mappings.STATE_MAPPING).
#
# Each map's last entry is the index's UNIQUE key, included so it can be appended
# as the final sort clause but excluded from the caller-facing allowlist below.
_PIPELINE_SORT_SPEC: dict[str, tuple[str, str]] = {
    "updated_at": ("updated_at", "date"),
    "created_at": ("created_at", "date"),
    "name": ("name.keyword", "keyword"),
    "status": ("status", "keyword"),
    "active": ("active", "boolean"),
    "trigger_types": ("trigger_types", "keyword"),
    "pipeline_id": ("pipeline_id", "keyword"),
}

#: Sort ``mode`` for fields that hold MULTIPLE values per document.
#:
#: Sorting by an array is only well-defined once you say which of its values to sort
#: on; without a mode OpenSearch picks min for ascending and max for descending, so
#: the same list reverses into a different grouping rather than the mirror image of
#: itself. Pinning ``min`` means "order by a pipeline's alphabetically-first trigger
#: kind" in both directions, which is what makes ascending and descending each
#: other's reverse — and what makes the column readable as a grouping.
_SORT_MODES: dict[str, str] = {"trigger_types": "min"}
_EXECUTION_SORT_SPEC: dict[str, tuple[str, str]] = {
    "start_time": ("start_time", "date"),
    "end_time": ("end_time", "date"),
    "duration_seconds": ("duration_seconds", "long"),
    "status": ("status", "keyword"),
    # Sorts on the `.keyword` sub-field: `pipeline_name` is `text` in STATE_MAPPING,
    # and sorting a `text` field is an OpenSearch error rather than an odd order.
    # Grouping a mixed-pipeline list by name is the companion to filtering by
    # pipeline — having narrowed to three pipelines, "show me them one block at a
    # time" is the next question, and the Hub had no way to ask it.
    "pipeline_name": ("pipeline_name.keyword", "keyword"),
    "execution_id": ("execution_id", "keyword"),
}

# The unique key each index paginates on. Every search appends this as the final
# sort clause — see `_build_sort`.
_PIPELINE_UNIQUE_FIELD = "pipeline_id"
_EXECUTION_UNIQUE_FIELD = "execution_id"

_VALID_PIPELINE_SORT_FIELDS = set(_PIPELINE_SORT_SPEC) - {_PIPELINE_UNIQUE_FIELD}
_VALID_EXECUTION_SORT_FIELDS = set(_EXECUTION_SORT_SPEC) - {_EXECUTION_UNIQUE_FIELD}
_VALID_SORT_NULLS = {"first", "last"}

#: The multi-value execution filter axes, as ``{axis: (filters field, doc field)}``.
#:
#: The axis name is the LIST ENDPOINT'S QUERY PARAM name, byte-identical, because the
#: client uses the axis it read options for to build the very filter it then sends. A
#: rename on one side and not the other yields a facet list that silently filters
#: nothing. Note ``environment`` (param) vs ``environment_slug`` (document field) —
#: the two genuinely differ, which is why this mapping is spelled out rather than
#: derived from either name.
#:
#: Ordered as the UI stacks the axes, so a response's groups need no client-side sort.
_EXECUTION_FACET_AXES: dict[str, tuple[str, str]] = {
    "status": ("status", "status"),
    "pipeline": ("pipeline", "pipeline_lineage_id"),
    "trigger_source": ("trigger_source", "trigger_source"),
    "environment": ("environment_slug", "environment_slug"),
}

#: Buckets per facet axis. "Tens of pipelines, not hundreds" is the expected scale, so
#: this is headroom rather than a limit anyone should reach — and when it IS reached
#: the response says so (``truncated``) instead of quietly presenting a partial list
#: as complete.
_FACET_BUCKET_SIZE = 200


def _execution_base_clauses(
    tenant_id: str,
    *,
    query: str | None = None,
    asset_lens_ids: set[str] | list[str] | None = None,
) -> list[dict[str, Any]]:
    """The clauses that are NOT a user-selectable axis: tenancy, lens, free text.

    Split out because the facet aggregations run ``global`` — outside the main query —
    and so must re-apply every one of these by hand. Omitting the tenant clause there
    would count another tenant's runs (a disclosure bug); omitting the asset-lens
    clause would leak the existence of pipelines the caller cannot see; omitting the
    free-text clause would offer options that contradict the search box.
    """
    clauses: list[dict[str, Any]] = [{"term": {"tenant_id": tenant_id}}]

    # Mandatory asset-ownership predicate for the asset lens (central, not
    # per-endpoint) — mirrors the mandatory tenant filter above.
    if asset_lens_ids is not None:
        clauses.append({"terms": {"involved_assets": sorted(set(asset_lens_ids))}})

    if query:
        clauses.append(
            {
                "bool": {
                    "should": [
                        {
                            "multi_match": {
                                "query": query,
                                "fields": ["pipeline_name^3", "subject_name^2", "error_message"],
                                "type": "best_fields",
                                "fuzziness": "AUTO",
                            }
                        },
                        # A file name is one token to the analyzer ("hap.mov"), so
                        # the words a person types ("hap", ".mov", "matrix-3") would
                        # never match it as text. Match them as a substring of the
                        # stored name instead, whatever its case.
                        {
                            "wildcard": {
                                "subject_name.keyword": {
                                    "value": f"*{_escape_wildcard(query)}*",
                                    "case_insensitive": True,
                                }
                            }
                        },
                    ],
                    "minimum_should_match": 1,
                }
            }
        )
    return clauses


def _escape_wildcard(text: str) -> str:
    """``text`` with the wildcard query's own operators made literal.

    A file name can hold ``*`` and ``?`` (and a search for one certainly can), and
    unescaped they would match anything rather than themselves.
    """
    return "".join(f"\\{char}" if char in "\\*?" else char for char in text.strip())


def _execution_filter_clauses(
    filters: ExecutionFilters | None, *, skip_axis: str | None = None
) -> list[dict[str, Any]]:
    """The narrowing clauses for a set of execution filters.

    Shared by ``search_executions`` and ``facet_executions`` so an option list can
    never describe a different result set than the rows it sits next to. Building the
    two independently is how a facet drifts into offering a value that returns an
    empty page.

    ``skip_axis`` omits one axis's own clause, which is what makes a multi-select in
    that axis usable: a count computed under the FULL filter set answers "how many
    match what I already picked", which for a value the user has not picked is always
    zero — so every sibling option reads as 0 and the user can never add a second
    pipeline to a selection they have already started.
    """
    if filters is None:
        return []

    clauses: list[dict[str, Any]] = []

    # `terms` for the multi-value axes — see `ExecutionFilters` for which is which and
    # why.
    #
    # Truthiness, not `is not None`: an EMPTY list must widen back to "all" rather
    # than emit `{"terms": {...: []}}`, which matches no documents. A cleared
    # multi-select would otherwise return an empty page.
    for axis, (attr, doc_field) in _EXECUTION_FACET_AXES.items():
        if axis == skip_axis:
            continue
        values = getattr(filters, attr)
        if values:
            clauses.append({"terms": {doc_field: list(values)}})

    # Not a facet axis: nothing offers a list of incarnations to pick from. It is the
    # exact filter a pipeline's own canvas uses for "the runs of this pipeline".
    if filters.pipeline_id:
        clauses.append({"terms": {"pipeline_id": list(filters.pipeline_id)}})

    # Single-value and range filters. Neither has a multi-select in front of it, so
    # `term`/`range` are correct here rather than the narrowing bug they would be on
    # an axis above.
    if filters.run_group_id is not None:
        clauses.append({"term": {"run_group_id": filters.run_group_id}})
    if filters.fan_out_group_id is not None:
        clauses.append({"term": {"fan_out_group_id": filters.fan_out_group_id}})
    # Correlation view: single-valued for the same reason as run_group_id.
    if filters.correlation_id is not None:
        clauses.append({"term": {"correlation_id": filters.correlation_id}})
    if filters.cause_execution_id is not None:
        clauses.append({"term": {"cause_execution_id": filters.cause_execution_id}})
    if filters.root_execution_id is not None:
        clauses.append({"term": {"root_execution_id": filters.root_execution_id}})
    if filters.start_time_from is not None or filters.start_time_to is not None:
        range_filter: dict[str, Any] = {}
        if filters.start_time_from is not None:
            range_filter["gte"] = filters.start_time_from
        if filters.start_time_to is not None:
            range_filter["lte"] = filters.start_time_to
        clauses.append({"range": {"start_time": range_filter}})

    return clauses


def _execution_exclusions(include_test: bool) -> list[dict[str, Any]]:
    """``must_not`` clauses shared by the list and the facets (test runs).

    Re-applied inside each facet aggregation for the same reason as the base clauses:
    a facet that counted test runs the list hides would report a pipeline that appears
    to have runs and then shows an empty page.
    """
    return [] if include_test else [{"term": {"is_test": True}}]


def _facet_bucket_label(bucket: dict[str, Any]) -> str | None:
    """The display label a facet bucket carries, if its axis attaches one.

    ``None`` — not the empty string, and not the bucket key — when there is no label
    sub-aggregation or it produced nothing. A caller must be able to tell "this axis
    has no separate label" from "the label is blank", because the first means *show
    the value* and the second would render an unclickable-looking blank row.
    """
    label_buckets = (bucket.get("label") or {}).get("buckets") or []
    if not label_buckets:
        return None
    label = label_buckets[0].get("key")
    return str(label) if label else None


def _read_execution_facets(response: dict[str, Any]) -> list[ExecutionFacet]:
    """Read facet buckets out of an aggregation response.

    Tolerant of a missing axis: an alias pointing at an index projected before an
    axis existed simply yields no options for it, which degrades to "nothing to pick"
    rather than raising and taking the whole filter panel down with it.

    Reads the ``axis -> values`` shape that ``facet_executions`` emits. There is no
    tolerance for the older ``axis -> scoped -> values`` nesting because writer and
    reader are the same module in the same Lambda — there is no deployment window in
    which one shape is written and the other read, so accepting both would only be
    dead code claiming a compatibility concern that does not exist.
    """
    aggregations = response.get("aggregations") or {}
    facets: list[ExecutionFacet] = []

    for axis in _EXECUTION_FACET_AXES:
        values_node = (aggregations.get(axis) or {}).get("values") or {}
        values: list[FacetValue] = []

        for bucket in values_node.get("buckets") or []:
            key = bucket.get("key")
            # An empty keyword is not something a user can pick, and offering it
            # would filter to "runs whose environment is the empty string".
            if key is None or key == "":
                continue
            values.append(
                FacetValue(
                    value=str(key),
                    count=int(bucket.get("doc_count", 0) or 0),
                    label=_facet_bucket_label(bucket),
                )
            )

        facets.append(
            ExecutionFacet(
                axis=axis,
                values=values,
                # OpenSearch reports exactly how many documents fell into buckets it
                # did not return, so truncation is a fact here rather than the guess
                # `len(buckets) == size` would be.
                truncated=int(values_node.get("sum_other_doc_count", 0) or 0) > 0,
            )
        )

    return facets


def _sort_clause(
    spec: dict[str, tuple[str, str]],
    sort_by: str,
    sort_order: str,
    nulls: str | None = None,
) -> dict[str, Any]:
    """One OpenSearch sort clause for an already-validated field."""
    sort_field, unmapped_type = spec[sort_by]
    clause: dict[str, Any] = {"order": sort_order, "unmapped_type": unmapped_type}
    mode = _SORT_MODES.get(sort_by)
    if mode is not None:
        clause["mode"] = mode
    if nulls is not None:
        # OpenSearch spells these `_first` / `_last`.
        clause["missing"] = f"_{nulls}"
    return {sort_field: clause}


def _build_sort(
    spec: dict[str, tuple[str, str]],
    *,
    sort_by: str,
    sort_order: str,
    unique_field: str,
    sort_nulls: str | None = None,
    secondary_sort_by: str | None = None,
    secondary_sort_order: str = "desc",
) -> list[dict[str, Any]]:
    """Build the sort chain: requested sort, optional secondary, unique key last.

    The unique key is the part that matters for correctness. ``search_after`` walks
    the sort values of the last row of the previous page, so if rows can TIE on
    every sort clause their relative order is undefined between two requests — and a
    tied row straddling a page boundary is returned twice, or never. Sorting by a
    low-cardinality field made that routine rather than theoretical: ``status`` has
    a handful of values across thousands of runs, so nearly every page boundary fell
    inside a tie. Appending a unique field gives every row a distinct sort position,
    which is what makes a cursor page deterministic.

    ``secondary_sort_by`` is the readable middle ground the client asks for (ties
    resolve to "then most recent first" rather than to id order). It is optional and
    NOT sufficient on its own: a timestamp is high-cardinality but not unique —
    executions fanned out from one trigger share a ``start_time`` to the millisecond.

    Clauses are deduplicated, so asking to sort by the secondary or the unique field
    directly does not emit it twice (which would waste a cursor component and, for
    the unique field, add a redundant clause to every page's cursor).
    """
    clauses = [_sort_clause(spec, sort_by, sort_order, sort_nulls)]
    used = {sort_by}

    if (
        secondary_sort_by is not None
        and secondary_sort_by not in used
        and secondary_sort_by in spec
    ):
        # No `missing` on the secondary: it exists to break ties, and a stable
        # placement for empties is the primary's business.
        clauses.append(_sort_clause(spec, secondary_sort_by, secondary_sort_order))
        used.add(secondary_sort_by)

    if unique_field not in used:
        # Direction is arbitrary (values are unique); desc keeps it consistent with
        # the default recency ordering.
        clauses.append(_sort_clause(spec, unique_field, "desc"))

    return clauses


class PipelineSearchClient:
    """OpenSearch search client with mandatory tenant isolation.

    Indexes:
      ml-pipelines            — Pipeline documents
      ml-pipeline-executions  — Execution documents

    FGAC: Registered under 'pipelines' category in DataPlaneStack.
    """

    def __init__(self, tenant_id: str, os_client: Any = None) -> None:
        if not tenant_id:
            raise ValueError("tenant_id is required for PipelineSearchClient")
        self._tenant_id = tenant_id
        self._client = os_client or _get_client()

    # ------------------------------------------------------------------
    # Pipeline search
    # ------------------------------------------------------------------

    def search_pipelines(
        self,
        query: str | None = None,
        filters: PipelineFilters | None = None,
        cursor: str | None = None,
        limit: int = 20,
        sort_by: str = "updated_at",
        sort_order: str = "desc",
        include_deleted: bool = False,
        visibility_filter: dict | None = None,
    ) -> tuple[list[PipelineSummary], str | None]:
        """Search pipelines with full-text query and/or filters.

        Always includes ``tenant_id`` filter for isolation.
        Returns ``(items, next_cursor)``.
        Raises ``SearchUnavailableError`` if OpenSearch is down.

        ``visibility_filter`` is a grant-compiled OpenSearch bool
        clause (see ``infra.filter_compiler.compile_visibility_filter``) applied
        as a MANDATORY ``must`` — mirroring the mandatory tenant filter — so a
        caller without any matching grant can never widen results past what
        their permission sets allow. ``None`` means "no grant-based narrowing"
        and MUST only be passed by non-governed surfaces (e.g. internal
        workers); the list route always passes a compiled filter.

        Soft-deleted pipelines (``status == "deleted"``) are excluded from
        results by default. Only previously-*deployed* pipelines reach the
        ``deleted`` status (drafts are hard-deleted), and they are hidden from
        every normal listing. Pass ``include_deleted=True`` for the admin
        recovery view that surfaces them for restore.
        """
        sort_by = sort_by if sort_by in _VALID_PIPELINE_SORT_FIELDS else "updated_at"
        sort_order = sort_order if sort_order in _VALID_SORT_ORDERS else "desc"

        # The pipelines index (_PIPELINES_MAPPING) types tenant_id / status /
        # team_id / project_id / tags as plain `keyword`, so term filters use
        # bare field names — NOT `.keyword` sub-fields, which only exist on the
        # `text` field `name`. This matches search_executions and the
        # grant-compiled visibility filters (infra/filter_compiler.py), which
        # already term-match bare fields. `.keyword` refs only worked while an
        # index was dynamically mapped; they match nothing on the explicit
        # mapping (and bare multi-token values match nothing on a dynamic one —
        # ensure_index_mappings converges indexes so this cannot recur).
        must: list[dict] = [{"term": {"tenant_id": self._tenant_id}}]
        must_not: list[dict] = []

        # Grant-compiled visibility narrowing — mandatory when
        # provided; composes with (never replaces) the tenant filter.
        if visibility_filter is not None:
            must.append(visibility_filter)

        # Hide soft-deleted pipelines from default listings (recycle-bin model).
        if not include_deleted:
            must_not.append({"term": {"status": "deleted"}})
            # Hide orphaned/malformed projections: an OpenSearch doc left behind
            # after its DynamoDB record was hard-deleted (or that never carried a
            # status) surfaces with an empty status and would otherwise render as
            # a nameless "Unknown" row. Every real pipeline always has a non-empty
            # status, so this only removes junk, never a legitimate pipeline.
            must_not.append({"term": {"status": ""}})

        if query:
            must.append(
                {
                    "multi_match": {
                        "query": query,
                        "fields": ["name^3", "previous_names^2", "description"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )

        if filters:
            if filters.status is not None:
                must.append({"term": {"status": filters.status}})
            if filters.active is not None:
                must.append({"term": {"active": filters.active}})
            if filters.team_id is not None:
                must.append({"term": {"team_id": filters.team_id}})
            if filters.project_id is not None:
                must.append({"term": {"project_id": filters.project_id}})
            if filters.tag is not None:
                must.append({"term": {"tags": filters.tag}})
            if filters.trigger_types:
                # Empty values are dropped so a trailing comma or a cleared control
                # widens back to "all" instead of matching nothing.
                wanted = [t.strip() for t in filters.trigger_types.split(",") if t.strip()]
                if wanted:
                    must.append({"terms": {"trigger_types": wanted}})
            if filters.uses_preset:
                # "Which pipelines use this preset?". A `term` on the
                # projection field added for this, so the answer is one query on the list
                # index rather than a read of every pipeline's `configuration`.
                #
                # Matched on the exact `presetId@origin` value the projection stores,
                # NOT on the bare id: a tenant copy shares its id with the system
                # preset it came from, so a bare-id match would report one preset's
                # usage as the other's — precisely the confusion the usage view
                # exists to resolve.
                must.append({"term": {"uses_presets": filters.uses_preset}})

        sort = _build_sort(
            _PIPELINE_SORT_SPEC,
            sort_by=sort_by,
            sort_order=sort_order,
            unique_field=_PIPELINE_UNIQUE_FIELD,
        )
        body: dict[str, Any] = {
            "query": {"bool": {"must": must, "must_not": must_not}},
            "size": limit,
            "sort": sort,
        }

        if cursor:
            search_after = _decode_cursor(cursor, len(sort))
            if search_after is not None:
                body["search_after"] = search_after

        try:
            resp = self._client.search(index=INDEX_PIPELINES, body=body)
        except OpenSearchException as exc:
            logger.exception("OpenSearch pipelines search failed", extra={"body": body})
            raise SearchUnavailableError() from exc

        hits = resp.get("hits", {}).get("hits", [])
        items = [PipelineDocumentMapper.from_document(h["_source"]) for h in hits]
        next_cursor = _next_cursor(hits, limit)
        return items, next_cursor

    # ------------------------------------------------------------------
    # Execution search
    # ------------------------------------------------------------------

    def search_executions(
        self,
        query: str | None = None,
        filters: ExecutionFilters | None = None,
        cursor: str | None = None,
        limit: int = 20,
        sort_by: str = "start_time",
        sort_order: str = "desc",
        sort_nulls: str | None = None,
        secondary_sort_by: str | None = None,
        secondary_sort_order: str = "desc",
        asset_lens_ids: set[str] | list[str] | None = None,
        include_test: bool = False,
    ) -> tuple[list[ExecutionSummary], str | None]:
        """Search executions with full-text query and/or filters.

        Always includes the ``tenant_id`` filter for isolation. When
        ``asset_lens_ids`` is provided (an asset-lens viewer without pipeline
        read), a MANDATORY ``involved_assets`` terms filter is applied centrally
        so only runs touching those authorized assets are
        ever returned — a malformed or overly-broad query can never widen past
        it. ``is_test`` runs are excluded by default.

        Returns ``(items, next_cursor)``. Raises ``SearchUnavailableError`` if
        OpenSearch is down.

        SORTING. ``sort_by`` / ``sort_order`` are clamped to the allowlist and fall
        back to ``start_time desc``. ``sort_nulls`` places empties for the nullable
        fields (``end_time``, ``duration_seconds``) — a running execution has neither,
        and the datastore default would otherwise put every in-flight run FIRST on an
        ascending sort. ``secondary_sort_by`` gives ties in a low-cardinality primary
        a readable order. A UNIQUE final sort clause is appended unconditionally so
        cursor pages cannot duplicate or skip tied rows — see ``_build_sort``.
        """
        sort_by = sort_by if sort_by in _VALID_EXECUTION_SORT_FIELDS else "start_time"
        sort_order = sort_order if sort_order in _VALID_SORT_ORDERS else "desc"
        sort_nulls = sort_nulls if sort_nulls in _VALID_SORT_NULLS else None
        if secondary_sort_by not in _VALID_EXECUTION_SORT_FIELDS:
            secondary_sort_by = None
        secondary_sort_order = (
            secondary_sort_order if secondary_sort_order in _VALID_SORT_ORDERS else "desc"
        )

        # The state documents (playback_mappings.STATE_MAPPING) type tenant_id /
        # status / pipeline_id as plain `keyword`, so term filters and
        # status-sort use the bare field names — NOT a `.keyword` sub-field
        # (which only exists on the `text` field pipeline_name).
        #
        # Predicates come from the shared builders so `facet_executions` narrows by
        # exactly the same rules; see `_execution_filter_clauses`.
        must: list[dict] = [
            *_execution_base_clauses(self._tenant_id, query=query, asset_lens_ids=asset_lens_ids),
            *_execution_filter_clauses(filters),
        ]
        must_not: list[dict] = _execution_exclusions(include_test)

        sort = _build_sort(
            _EXECUTION_SORT_SPEC,
            sort_by=sort_by,
            sort_order=sort_order,
            unique_field=_EXECUTION_UNIQUE_FIELD,
            sort_nulls=sort_nulls,
            secondary_sort_by=secondary_sort_by,
            secondary_sort_order=secondary_sort_order,
        )
        bool_query: dict[str, Any] = {"must": must}
        if must_not:
            bool_query["must_not"] = must_not
        body: dict[str, Any] = {
            "query": {"bool": bool_query},
            "size": limit,
            "sort": sort,
        }

        if cursor:
            search_after = _decode_cursor(cursor, len(sort))
            if search_after is not None:
                body["search_after"] = search_after

        try:
            resp = self._client.search(index=STATE_READ_ALIAS, body=body)
        except OpenSearchException as exc:
            logger.exception("OpenSearch executions search failed", extra={"body": body})
            raise SearchUnavailableError() from exc

        hits = resp.get("hits", {}).get("hits", [])
        items = [ExecutionDocumentMapper.from_document(h["_source"]) for h in hits]
        next_cursor = _next_cursor(hits, limit)
        return items, next_cursor

    # ------------------------------------------------------------------
    # Execution facets
    # ------------------------------------------------------------------

    def facet_executions(
        self,
        query: str | None = None,
        filters: ExecutionFilters | None = None,
        asset_lens_ids: set[str] | list[str] | None = None,
        include_test: bool = False,
    ) -> list[ExecutionFacet]:
        """Enumerate the distinct values present on each filterable axis.

        This is what the Hub's filter controls are populated from. It exists because
        the alternative was deriving options from whichever rows had happened to load
        (``useObservedValues`` on the client), which can only ever offer what has
        scrolled past and carries no counts — so a pipeline that ran once last week
        was unfindable, and a free-text box required knowing the exact stored token.

        Takes the SAME arguments as ``search_executions`` and applies the same
        predicates through the same builders, so the options describe the rows the
        caller would actually get. In particular the tenant filter, the asset-lens
        predicate and the ``is_test`` exclusion all hold here: an option list is a
        read, and a value leaked into it discloses that a pipeline exists just as
        surely as a row would.

        ONE request, not one per axis. Each axis is a ``global`` aggregation — see
        below for why that is required — and OpenSearch evaluates them all in a single
        pass with ``size: 0``, so no documents come back.

        Returns one ``ExecutionFacet`` per axis, in ``_EXECUTION_FACET_AXES`` order.
        Raises ``SearchUnavailableError`` if OpenSearch is down, so the caller can
        degrade to "no options" rather than fail the page — the filters are an aid,
        not the content.
        """
        base_clauses = _execution_base_clauses(
            self._tenant_id, query=query, asset_lens_ids=asset_lens_ids
        )
        exclusions = _execution_exclusions(include_test)

        aggs: dict[str, Any] = {}
        for axis, (_attr, doc_field) in _EXECUTION_FACET_AXES.items():
            # Every OTHER axis's selection applies; this axis's own does not. See
            # `_execution_filter_clauses` — without the skip, picking one pipeline
            # collapses the pipeline list to that single option and there is no way
            # to add a second.
            scope: list[dict[str, Any]] = [
                *base_clauses,
                *_execution_filter_clauses(filters, skip_axis=axis),
            ]
            scope_query: dict[str, Any] = {"bool": {"filter": scope}}
            if exclusions:
                scope_query["bool"]["must_not"] = list(exclusions)

            values_agg: dict[str, Any] = {"terms": {"field": doc_field, "size": _FACET_BUCKET_SIZE}}
            if axis == "pipeline":
                # Bucket on the LINEAGE and carry the name as a label. Not on the
                # name: a pipeline can be renamed, so its older runs hold the old
                # name, and two pipelines may share one over time. Not on the pipeline
                # id either: a default pipeline that is installed again gets a new id,
                # so its runs would split into one option per incarnation, all with
                # the same name.
                #
                # The label is the name from the pipeline's MOST RECENT run —
                # `terms` size 1 ordered by a sub-`max` of start_time — because after
                # a rename the current name is the one a reader recognises, while the
                # most COMMON name across history would be the old one for a long
                # time. The label is display-only: if this picks a stale name the
                # filter still sends the lineage, so the consequence is cosmetic.
                values_agg["aggs"] = {
                    "label": {
                        "terms": {
                            "field": "pipeline_name.keyword",
                            "size": 1,
                            "order": {"latest_run": "desc"},
                        },
                        "aggs": {"latest_run": {"max": {"field": "start_time"}}},
                    }
                }

            aggs[axis] = {
                # A plain `filter` aggregation, NOT `global`. The templates facet
                # implementation this pattern came from needs `global` because its main
                # query does the narrowing, so a `filter` sub-aggregation could only
                # ever shrink what the query already matched and never widen back to
                # show a selected value's siblings. Here the main query is `match_all`
                # (this read returns no rows), so the document set is already the whole
                # index and `global` bought a second collection tree and an extra
                # response level for nothing.
                #
                # That makes the two halves load-bearing TOGETHER: the filter below is
                # the only narrowing, which is only true while the query stays
                # `match_all`. Give this request a real query and every axis silently
                # narrows to it — so the query is pinned by a test.
                "filter": scope_query,
                "aggs": {"values": values_agg},
            }

        body: dict[str, Any] = {
            # No rows: this is an aggregation-only read. Asking for documents here
            # would double the cost of every filter-panel open for data nobody reads.
            "size": 0,
            # MUST stay `match_all` — see the per-axis note above. All narrowing lives
            # in the per-axis filters so that each axis can drop its OWN selection.
            "query": {"match_all": {}},
            "aggs": aggs,
        }

        try:
            resp = self._client.search(index=STATE_READ_ALIAS, body=body)
        except OpenSearchException as exc:
            logger.exception("OpenSearch executions facet failed", extra={"body": body})
            raise SearchUnavailableError() from exc

        return _read_execution_facets(resp)
