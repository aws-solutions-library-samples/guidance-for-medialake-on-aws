"""Web Search node handler (1.0.0) — search the web and return citations..

Runs each query through AgentCore Web Search (``medialake_node_core.web_search``) and
returns, per query, the citations: ``{rank, url, title, publishedAt, domain}``. Generic
on purpose: fact checks, enrichment, research steps, a list of names to look up.

## Queries

* **Queries Path**: a dot-path in the input to a string or a list of strings.
* **Query Template** + **Items Path**: one query per item, ``{field}`` placeholders read
  from the item (``{name} {affiliation}``). An item whose placeholders are all empty
  gets no query.
* **Query**: one static query.

Duplicate queries (after whitespace and case folding) are searched once and their
result is shared.

## No stored result text

The search results' text is read in memory only. With **Answer** set (a model and a
prompt), the node sends each query's results to the model and returns the model's
answer and the citations it was given; without it, the node returns citations alone.
``calls.json`` keeps each search call with its result text replaced by its length
(``web_search.activate``). An account that turns on Bedrock model-invocation logging
would log the text with the answer request.

## Map Items

Read-only and Map-compatible: as a Map Items processor each chunk item is one query
source (Query Template over the item), and the node returns ``results`` in item order.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from medialake_node_core import web_search  # noqa: E402
from medialake_node_core.web_search import (  # noqa: E402
    MAX_QUERY_CHARS,
    MAX_RESULTS,
    WebSearchClient,
    citations,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)

__all__ = ["MAX_QUERIES", "handler"]

#: Most distinct queries one step searches. Keeps a step inside its timeout and the
#: account's shared 10-requests-per-second Web Search quota.
MAX_QUERIES = 100

#: Characters of each result's text sent to the answer model.
_SNIPPET_CHARS = 600

_PLACEHOLDER = re.compile(r"\{([A-Za-z0-9_.\-]+)\}")
_EFFORTS = ("none", "low", "medium", "high")

#: Set by tests to inject a fake bedrock-agentcore client.
_client_factory: Any = None


def _prompt_ref(prompt: dict[str, Any]) -> dict[str, str]:
    """The ``promptRef`` the Models service compiles: id plus ONE of version, label, range (default ``^1``)."""
    ref = {"promptId": prompt["promptId"]}
    for key in ("version", "label", "range"):
        value = prompt.get(key)
        if isinstance(value, str) and value.strip():
            ref[key] = value.strip()
            return ref
    ref["range"] = "^1"
    return ref


def _prompt_label(ref: dict[str, str]) -> str:
    """How the binding is described in attribution (``^1``, ``production``, ``1.2.0``)."""
    return str(ref.get("version") or ref.get("label") or ref.get("range") or "")


def _walk(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.lstrip("-").isdigit():
            index = int(part)
            current = current[index] if -len(current) <= index < len(current) else None
        else:
            return None
    return current


def _render(template: str, item: Any) -> str:
    """Fill ``{field}`` placeholders from *item*; empty when every placeholder is empty."""
    filled = 0

    def value(match: re.Match[str]) -> str:
        nonlocal filled
        raw = _walk(item, match.group(1)) if isinstance(item, dict) else None
        if raw is None and match.group(1) in ("value", "item") and not isinstance(item, dict):
            raw = item
        text = " ".join(str(raw).split()) if raw not in (None, "") else ""
        filled += bool(text)
        return text

    out = _PLACEHOLDER.sub(value, template)
    has_placeholders = bool(_PLACEHOLDER.search(template))
    if has_placeholders and not filled:
        return ""
    return " ".join(out.split())


def _strings(value: Any, name: str) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v or "").strip()]
    raise NodeContractError(f"web-search: {name} must be a list of strings")


def _number(config: dict[str, Any], name: str, default: float, lo: float, hi: float) -> float:
    raw = config.get(name)
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise NodeContractError(f"web-search: {name} must be a number") from exc
    if not lo <= value <= hi:
        raise NodeContractError(f"web-search: {name} must be between {lo:g} and {hi:g}")
    return value


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    answer = bool(config.get("answer"))
    model, prompt = config.get("model"), config.get("prompt")
    if answer and (not model or not isinstance(prompt, dict) or not prompt.get("promptId")):
        raise NodeContractError("web-search: Answer needs a Model and a Prompt")
    effort = str(config.get("reasoningEffort") or "none")
    if effort not in _EFFORTS:
        raise NodeContractError(f"web-search: reasoningEffort must be one of {_EFFORTS}")
    return {
        "queries_path": str(config.get("queriesPath") or "").strip(),
        "template": str(config.get("queryTemplate") or "").strip(),
        "items_path": str(config.get("itemsPath") or "").strip(),
        "query": str(config.get("query") or "").strip(),
        "max_results": int(_number(config, "maxResults", 5, 1, MAX_RESULTS)),
        "include": _strings(config.get("includeDomains"), "includeDomains"),
        "exclude": _strings(config.get("excludeDomains"), "excludeDomains"),
        # A date from an earlier step arrives already resolved through a
        # {{nodes.<alias>.output...}} reference; the client validates the format.
        "after": config.get("publishedAfter") or None,
        "before": config.get("publishedBefore") or None,
        "concurrency": int(_number(config, "searchConcurrency", 2, 1, 10)),
        "budget": _number(config, "timeBudgetSeconds", 120, 5, 840),
        "answer": answer,
        "model": model,
        "prompt": prompt if isinstance(prompt, dict) else None,
        "max_tokens": int(_number(config, "maxTokens", 2000, 64, 32000)),
        "effort": effort,
    }


def _sources(s: dict[str, Any], data: Any, *, chunk_items: list[Any] | None) -> list[str]:
    """One query per source, in order ('' where a source has no query)."""
    if chunk_items is not None:
        if not s["template"]:
            raise NodeContractError("web-search: as a Map Items processor, set Query Template")
        return [_render(s["template"], item) for item in chunk_items]
    if s["template"]:
        items = _walk(data, s["items_path"]) if s["items_path"] else data
        if not isinstance(items, list):
            raise NodeContractError(
                f"web-search: Items Path {s['items_path']!r} does not hold a list"
            )
        return [_render(s["template"], item) for item in items]
    if s["queries_path"]:
        value = _walk(data, s["queries_path"])
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return [str(v) if isinstance(v, str | int | float) else "" for v in value]
        raise NodeContractError(
            f"web-search: Queries Path {s['queries_path']!r} holds no string or list"
        )
    if s["query"]:
        return [s["query"]]
    raise NodeContractError("web-search: set Query, Queries Path, or Query Template")


def _key(query: str) -> str:
    return " ".join(query.split())[:MAX_QUERY_CHARS].casefold()


def _answer(ctx: NodeContext, s: dict[str, Any], query: str, outcome: Any) -> dict[str, Any]:
    """Ask the model about one query's results. Text goes in the request only."""
    sources = [
        {
            "n": r.rank,
            "title": r.title,
            "url": r.url,
            "publishedAt": r.published_at,
            "text": web_search.neutralize(r.text)[:_SNIPPET_CHARS],
        }
        for r in outcome.results
    ]
    invoke_input: dict[str, Any] = {"maxTokens": s["max_tokens"]}
    if s["effort"] != "none":
        invoke_input["reasoning"] = {"effort": s["effort"]}
    try:
        result = ctx.models.invoke(
            model=s["model"],
            input=invoke_input,
            mode="chat",
            prompt={
                "type": "prompt_service",
                "promptRef": _prompt_ref(s["prompt"]),
                "variables": {
                    "query": query,
                    "results": json.dumps(sources, ensure_ascii=False),
                },
            },
            metadata={
                "nodeId": ctx.node_id,
                "instanceId": ctx.instance_id,
                "pipelineId": ctx.pipeline_id,
                "executionId": ctx.execution_id,
            },
        )
    except Exception as exc:  # noqa: BLE001 - one query's answer, never the step
        ctx.logger.warning("web-search: answer failed", extra={"error": type(exc).__name__})
        return {"error": "answer_error"}
    record = getattr(ctx, "record_model_invocation_from_result", None)
    if callable(record):
        record(
            result,
            prompt_id=s["prompt"]["promptId"],
            prompt_alias=_prompt_label(_prompt_ref(s["prompt"])),
        )
    output = result.get("output") or {}
    if isinstance(output.get("object"), dict | list):
        return {"answer": output["object"]}
    messages = output.get("messages") or []
    content = messages[0].get("content") if messages and isinstance(messages[0], dict) else ""
    if isinstance(content, list):
        content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return {"answer": str(content or "")}


def _is_chunk(ctx: NodeContext, data: Any) -> bool:
    return (
        getattr(ctx, "map_block", None) is not None
        and getattr(ctx, "chunk_index", None) is not None
        and isinstance(data, dict)
        and isinstance(data.get("items"), list)
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Search every query and return citations (and answers, when asked)."""
    data: Any = inputs.data or {}
    s = _settings(dict(ctx.config or {}))
    chunk_items = data["items"] if _is_chunk(ctx, data) else None
    queries = _sources(s, data, chunk_items=chunk_items)

    distinct: list[str] = []
    seen: dict[str, int] = {}
    for query in queries:
        key = _key(query)
        if key and key not in seen:
            seen[key] = len(distinct)
            distinct.append(" ".join(query.split())[:MAX_QUERY_CHARS])
    if len(distinct) > MAX_QUERIES:
        raise NodeContractError(
            f"web-search: {len(distinct)} distinct queries is more than {MAX_QUERIES}; "
            "split them with Map Items"
        )

    web_search.activate()
    try:
        client = WebSearchClient(
            max_results=s["max_results"],
            include_domains=s["include"],
            exclude_domains=s["exclude"],
            published_after=s["after"],
            published_before=s["before"],
            time_budget_seconds=s["budget"],
            client=_client_factory() if _client_factory else None,
            logger=ctx.logger,
        )
    except ValueError as exc:
        raise NodeContractError(f"web-search: {exc}") from exc

    outcomes = client.search_many(distinct, concurrency=s["concurrency"])
    by_query: list[dict[str, Any]] = []
    for query, outcome in zip(distinct, outcomes, strict=True):
        row: dict[str, Any] = {
            "query": query,
            "status": outcome.status,
            "results": citations(outcome.results),
        }
        if outcome.error:
            row["error"] = outcome.error
        if s["answer"] and outcome.status == "ok" and outcome.results:
            row.update(_answer(ctx, s, query, outcome))
        by_query.append(row)

    results: list[dict[str, Any] | None] = [
        by_query[seen[_key(q)]] if _key(q) in seen else None for q in queries
    ]
    errored = sum(1 for row in by_query if row["status"] == "error")
    if client.degraded is not None:
        status = "degraded"
    elif errored:
        status = "partial"
    else:
        status = "ok"
    report = {
        "status": status,
        "degraded_reason": client.degraded[0] if client.degraded else None,
        "queries": len(queries),
        "searched": client.searched,
        "distinct": len(distinct),
        "errored": errored,
        "results": sum(len(row["results"]) for row in by_query),
        "snippets_neutralized": sum(o.neutralized for o in outcomes),
    }
    ctx.logger.info("web-search", extra={k: v for k, v in report.items() if k != "results"})
    return NodeOutput(data={"results": results, "web_search": report})
