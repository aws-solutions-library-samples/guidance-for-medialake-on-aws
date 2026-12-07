"""GET /pipelines — List pipelines via OpenSearch with filters and pagination."""

from __future__ import annotations

from dataclasses import asdict

import boto3
from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from aws_lambda_powertools.event_handler.openapi.params import Query
from infra.backlog_metrics import buffered_event_counts
from infra.filter_compiler import visibility_filter_for_current_user
from infra.search_client import (
    PipelineFilters,
    PipelineSearchClient,
    SearchUnavailableError,
)

from shared_utilities import get_current_context, json_response, paginated_response

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy SQS client
# ---------------------------------------------------------------------------

_sqs_client = None


def _get_sqs_client():
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def _clean_trigger_types(values: list[str] | None) -> str | None:
    """Normalize the trigger filter from either wire shape into one comma string.

    Bound as ``list[str]`` because a multi-select can send the axis either way:
    repeated params (``trigger_types=a&trigger_types=b``) or one comma-joined value
    (``trigger_types=a,b``). Declared as ``str`` it took only the second, and a client
    using the first silently lost every value past the framework's choice of one —
    the failure being invisible is what makes it worth handling here.

    Splitting on commas again is a no-op when the framework already split, and it
    keeps this function's behaviour readable on its own rather than being a fact about
    the request parser. Same approach as ``_clean`` in ``list_executions``.

    ``None`` means "no filter": an empty value must widen back to all, because an
    empty ``terms`` list downstream matches no documents at all.
    """
    if values is None:
        return None
    parts = [part.strip() for value in values if value for part in value.split(",") if part.strip()]
    return ",".join(parts) or None


def register_list_pipelines_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines route on the given resolver."""

    @app.get("/pipelines")
    @tracer.capture_method
    def list_pipelines(
        q: str | None = Query(default=None),
        status: str | None = Query(default=None),
        active: str | None = Query(default=None),
        team_id: str | None = Query(default=None),
        project_id: str | None = Query(default=None),
        tag: str | None = Query(default=None),
        trigger_types: list[str] | None = Query(default=None),
        uses_preset: str | None = Query(default=None, alias="usesPreset"),
        cursor: str | None = Query(default=None),
        page_size: int = Query(default=20, ge=1, le=100, alias="pageSize"),
        sort_by: str = Query(default="updated_at"),
        sort_order: str = Query(default="desc"),
    ):
        """List pipelines with OpenSearch-powered search, filtering, and pagination.

        Mandatory tenant_id filter is enforced by PipelineSearchClient at
        construction time.
        """
        ctx = get_current_context()

        # Parse active as boolean if provided
        active_bool: bool | None = None
        if active is not None:
            active_bool = active.lower() in ("true", "1", "yes")

        filters = PipelineFilters(
            status=status,
            active=active_bool,
            team_id=team_id,
            project_id=project_id,
            tag=tag.strip().lower() if tag else None,
            trigger_types=_clean_trigger_types(trigger_types),
            # "Which pipelines use this preset?". The value is the exact
            # `presetId@origin` pair the search projection stores; a bare id would
            # conflate a tenant copy with the system preset it came from.
            uses_preset=uses_preset.strip() if uses_preset else None,
        )

        # Grant-compiled visibility: the list shows exactly
        # the pipelines the caller holds a ``view`` grant for. Compiled live
        # from current grants (no stale materialization); zero grants compile
        # to match_none — an honest empty list, never an error or a bypass.
        visibility_filter = visibility_filter_for_current_user(
            ctx.tenant_id,
            ctx.user_id,
            list(ctx.teams or []),
            action="view",
            role=getattr(ctx, "member_role", "") or None,
        )

        try:
            search_client = PipelineSearchClient(tenant_id=ctx.tenant_id)
            items, next_cursor = search_client.search_pipelines(
                query=q,
                filters=filters,
                cursor=cursor,
                limit=page_size,
                sort_by=sort_by,
                sort_order=sort_order,
                visibility_filter=visibility_filter,
            )
        except SearchUnavailableError:
            return json_response(
                data={
                    "error": "SEARCH_UNAVAILABLE",
                    "message": "Search service is temporarily unavailable. Please retry.",
                    "retryable": True,
                },
                status_code=503,
            )

        dicts = [asdict(item) for item in items]

        # Enrich DEPLOYED pipelines with their trigger-queue backlog depth.
        # Best-effort: a failure in the fan-out leaves counts as None so the
        # list response is still returned.
        try:
            deployed = [d for d in dicts if d.get("status") == "deployed"]
            counts = buffered_event_counts(_get_sqs_client(), deployed)
        except Exception:  # noqa: BLE001
            counts = {}

        for d in dicts:
            if d.get("status") == "deployed":
                d["buffered_event_count"] = counts.get(d["pipeline_id"])
            else:
                d["buffered_event_count"] = None

        # Environment truth: env → alias → served version
        # (+ "N behind" gap) on every list row, from the same store the canvas
        # header reads. Best-effort — enrichment must never break the list.
        try:
            from domain.promotion import versions_behind

            try:  # Lambda runtime layout vs test layout
                from routes.manage_aliases import get_aliases_for
            except ImportError:
                from pipelines.api.routes.manage_aliases import get_aliases_for

            for d in dicts:
                aliases = get_aliases_for(ctx.tenant_id, d["pipeline_id"])
                latest = d.get("current_version") or 1
                d["environment_aliases"] = [
                    {
                        "alias": name,
                        "version": info.get("version"),
                        "environment": info.get("environment"),
                        "versions_behind": versions_behind(info.get("version"), latest),
                        "updated_at": info.get("updated_at"),
                    }
                    for name, info in aliases.items()
                ]
        except Exception:  # noqa: BLE001 — enrichment only
            for d in dicts:
                d.setdefault("environment_aliases", [])

        return paginated_response(
            items=dicts,
            next_cursor=next_cursor,
            has_more=next_cursor is not None,
            page_size=page_size,
        )
