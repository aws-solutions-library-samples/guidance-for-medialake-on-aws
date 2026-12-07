"""AgentCore Web Search for pipeline nodes: one client, one no-store rule..

Every node that searches the web (``web-search``, ``classify-entities-web``) goes
through :class:`WebSearchClient`, so they share:

* **The call.** ``bedrock-agentcore`` ``InvokeWebSearch`` on the AWS-managed
  ``web-search.v1`` tool, with ``maxResults`` (1-25), a domain include/exclude filter
  (up to 100 each) and a published-date window. The pipeline role's grant for it is
  attached only to pipelines containing one of
  ``shared_utilities.web_search_features.WEB_SEARCH_NODE_TYPES``.
* **Concurrency and a time budget.** :meth:`WebSearchClient.search_many` runs queries
  on a small pool and stops starting new ones when the budget is spent; Web Search
  allows 10 requests per second per account and Region, shared by every pipeline.
* **Fault classes.** ``AccessDeniedException`` / ``ResourceNotFoundException`` and an
  SDK without the operation are configuration faults: the first one opens a breaker so
  the rest of the run does not repeat it, and the node reports ``degraded``. Anything
  else fails only that query.
* **Neutralised text.** Path-traversal syntax (``../``, encoded forms, ``etc/passwd``)
  is removed from titles and text before any request a node builds from them, because
  AWS WAF's GenericLFI rule refuses such a body.
* **No stored result text.** Result text is kept in memory only. :func:`activate`
  registers a ``call_recorder`` filter that replaces every ``InvokeWebSearch``
  response's ``results[].text`` with its length in ``calls.json``, and
  :func:`citations` is the only form a node writes out (``{url, title, publishedAt,
  domain}``).
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

__all__ = [
    "MAX_DOMAINS",
    "MAX_QUERY_CHARS",
    "MAX_RESULTS",
    "WEB_SEARCH_ID",
    "SearchResult",
    "WebSearchClient",
    "WebSearchOutcome",
    "activate",
    "citations",
    "neutralize",
    "without_result_text",
]

#: The AWS-managed AgentCore Web Search tool.
WEB_SEARCH_ID = "web-search.v1"

#: ``InvokeWebSearch`` limits (botocore ``bedrock-agentcore`` 2024-02-28).
MAX_QUERY_CHARS = 200
MAX_RESULTS = 25
MAX_DOMAINS = 100
_MAX_DOMAIN_CHARS = 253

#: Longest text kept per result in memory, and title written per citation.
MAX_TEXT_CHARS = 2000
MAX_TITLE_CHARS = 300

#: Error codes that mean the deployment, not the query, is wrong.
CONFIG_FAULTS: dict[str, tuple[str, str]] = {
    "AccessDeniedException": (
        "access_denied",
        "grant bedrock-agentcore:InvokeWebSearch on tool/web-search.v1 in the pipeline role "
        "and the permissions boundary (redeploy the pipelines stack, then the pipeline)",
    ),
    "ResourceNotFoundException": (
        "tool_not_found",
        f"check that the web search tool id {WEB_SEARCH_ID!r} exists in this Region",
    ),
    "sdk_missing_operation": (
        "sdk_missing_operation",
        "redeploy layers: the Lambda's boto3 has no bedrock-agentcore invoke_web_search",
    ),
}

_DOT = r"(?:\.|%2e|%252e|%c0%ae|%e0%80%ae|\uff0e)"
_SEP = r"(?:/|\\|%2f|%5c|%252f|%255c|%c0%af|%c1%9c|\uff0f|\uff3c)"
_TRAVERSAL = re.compile(rf"{_DOT}{{2,}}\s*{_SEP}+", re.IGNORECASE)
_SYSTEM_FILES = re.compile(
    rf"\b(etc){_SEP}(passwd|shadow|hosts|group)\b|\b(proc){_SEP}(self)\b"
    rf"|\b(win|boot)\.(ini)\b|{_SEP}(?=system32\b)",
    re.IGNORECASE,
)
_TRAVERSAL_PASSES = 3
_DOMAIN = re.compile(r"^(?=.{1,253}$)(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$")


def neutralize(text: Any) -> str:
    """Text with path-traversal syntax removed, every word kept.

    A dot run followed by separators becomes one space (up to three passes, so
    ``....//`` goes too); the separator inside a well-known system file name becomes a
    space (``etc/passwd`` -> ``etc passwd``). Never applied to URLs: a citation must equal
    the URL the search returned.
    """
    if not isinstance(text, str) or not text:
        return text if isinstance(text, str) else ""
    out = text
    for _ in range(_TRAVERSAL_PASSES):
        cleaned = _TRAVERSAL.sub(" ", out)
        if cleaned == out:
            break
        out = cleaned

    def spaced(match: re.Match[str]) -> str:
        parts = [g for g in match.groups() if g]
        return " ".join(parts) if parts else " "

    return _SYSTEM_FILES.sub(spaced, out)


def _iso(value: Any) -> str | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        try:
            moment = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _http_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    parsed = urlparse(value.strip())
    return value.strip() if parsed.scheme in ("http", "https") and parsed.netloc else None


def _domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def clean_domains(values: Iterable[Any], name: str) -> list[str]:
    """Validated, de-duplicated domains for a filter. Raises ValueError on a bad one."""
    out: list[str] = []
    for raw in values or []:
        domain = str(raw or "").strip().lower()
        if domain.startswith(("http://", "https://")):
            domain = _domain_of(domain)
        domain = domain.removeprefix("www.").rstrip(".")
        if not domain:
            continue
        if len(domain) > _MAX_DOMAIN_CHARS or not _DOMAIN.match(domain):
            raise ValueError(f"{name}: {raw!r} is not a domain name")
        if domain not in out:
            out.append(domain)
    if len(out) > MAX_DOMAINS:
        raise ValueError(f"{name}: at most {MAX_DOMAINS} domains, got {len(out)}")
    return out


@dataclass(frozen=True)
class SearchResult:
    """One result. ``text`` is in memory only; never write it out (use :func:`citations`)."""

    rank: int
    url: str | None
    title: str | None
    published_at: str | None
    domain: str | None
    text: str = field(repr=False, default="")


@dataclass
class WebSearchOutcome:
    """One query's outcome: ``ok`` with results, or ``error`` with a reason."""

    query: str
    status: str  # "ok" | "error"
    results: list[SearchResult] = field(default_factory=list)
    error: str | None = None
    error_code: str | None = None
    neutralized: int = 0


def citations(results: Iterable[SearchResult], limit: int | None = None) -> list[dict[str, Any]]:
    """The storable form of results: ``{rank, url, title, publishedAt, domain}``."""
    out = [
        {
            "rank": r.rank,
            "url": r.url,
            "title": r.title,
            "publishedAt": r.published_at,
            "domain": r.domain,
        }
        for r in results
    ]
    return out if limit is None else out[:limit]


def _omitted(text: Any) -> str:
    return f"<web result text omitted, {len(text) if isinstance(text, str) else 0} chars>"


def without_result_text(entry: dict[str, Any]) -> dict[str, Any]:
    """A ``call_recorder`` filter: an ``InvokeWebSearch`` call keeps its target, status,
    timing, query and URLs; each result's ``text`` becomes its length."""
    if entry.get("kind") == "aws" and entry.get("operation") == "InvokeWebSearch":
        response = entry.get("response")
        results = response.get("results") if isinstance(response, dict) else None
        for result in results if isinstance(results, list) else []:
            if isinstance(result, dict) and "text" in result:
                result["text"] = _omitted(result["text"])
    return entry


def activate() -> None:
    """Register :func:`without_result_text` on this invocation's call recording.

    Call once at the start of a handler that searches. A no-op when recording is off.
    """
    from medialake_node_core import call_recorder

    call_recorder.add_filter(without_result_text)


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or type(exc).__name__)
    return type(exc).__name__


def _build_boto_client() -> Any:
    import boto3
    from botocore.config import Config

    return boto3.client(
        "bedrock-agentcore",
        config=Config(
            retries={"mode": "adaptive", "max_attempts": 6},
            connect_timeout=5,
            read_timeout=20,
        ),
    )


class WebSearchClient:
    """Runs web searches with one client, a breaker for configuration faults and a budget.

    *client* is a boto3 ``bedrock-agentcore`` client (built lazily when omitted), so tests
    inject a fake. *clock* defaults to :func:`time.monotonic`.
    """

    def __init__(
        self,
        *,
        max_results: int = 5,
        include_domains: Iterable[str] = (),
        exclude_domains: Iterable[str] = (),
        published_after: Any = None,
        published_before: Any = None,
        time_budget_seconds: float = 120.0,
        client: Any = None,
        clock: Callable[[], float] = time.monotonic,
        logger: Any = None,
    ) -> None:
        if not 1 <= int(max_results) <= MAX_RESULTS:
            raise ValueError(f"max_results must be between 1 and {MAX_RESULTS}")
        self.max_results = int(max_results)
        self.include_domains = clean_domains(include_domains, "includeDomains")
        self.exclude_domains = clean_domains(exclude_domains, "excludeDomains")
        self.published_after = self._date(published_after, "publishedAfter")
        self.published_before = self._date(published_before, "publishedBefore")
        if (
            self.published_after
            and self.published_before
            and self.published_after > self.published_before
        ):
            raise ValueError("publishedAfter must not be later than publishedBefore")
        self.budget = float(time_budget_seconds)
        self._client = client
        self._clock = clock
        self._started = clock()
        self._lock = threading.Lock()
        self._log = logger
        #: The configuration fault that stopped searching, as ``(reason, code, remedy)``.
        self.degraded: tuple[str, str, str] | None = None
        self.searched = 0

    @staticmethod
    def _date(value: Any, name: str) -> datetime | None:
        if value in (None, ""):
            return None
        iso = _iso(value)
        if iso is None:
            raise ValueError(f"{name} must be an ISO 8601 date or date-time, not {value!r}")
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))

    def filters(self) -> dict[str, Any]:
        """The ``filters`` argument for ``InvokeWebSearch``; empty when none are set."""
        out: dict[str, Any] = {}
        domain: dict[str, Any] = {}
        if self.include_domains:
            domain["include"] = list(self.include_domains)
        if self.exclude_domains:
            domain["exclude"] = list(self.exclude_domains)
        if domain:
            out["domainFilter"] = domain
        dates: dict[str, Any] = {}
        if self.published_after:
            dates["publishedAfter"] = self.published_after
        if self.published_before:
            dates["publishedBefore"] = self.published_before
        if dates:
            out["publishedDateFilter"] = dates
        return out

    def over_budget(self) -> bool:
        return self._clock() - self._started > self.budget

    def _trip(self, code: str) -> None:
        reason, remedy = CONFIG_FAULTS[code]
        with self._lock:
            if self.degraded is not None:
                return
            self.degraded = (reason, code, remedy)
        if self._log is not None:
            self._log.error(
                f"web search unavailable ({code}); no further searches in this run. "
                f"Remedy: {remedy}",
                extra={"error_code": code, "degraded_reason": reason},
            )

    def search(self, query: str) -> WebSearchOutcome:
        """One query. Never raises for a search fault; the outcome carries it."""
        query = " ".join(str(query or "").split())[:MAX_QUERY_CHARS]
        if not query:
            return WebSearchOutcome(query, "error", error="empty_query")
        if self.degraded is not None:
            return WebSearchOutcome(query, "error", error="web_search_unavailable")
        if self.over_budget():
            return WebSearchOutcome(query, "error", error="time_budget")
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = _build_boto_client()
        invoke = getattr(self._client, "invoke_web_search", None)
        if invoke is None:
            self._trip("sdk_missing_operation")
            return WebSearchOutcome(query, "error", error="web_search_unavailable")
        kwargs: dict[str, Any] = {
            "webSearchId": WEB_SEARCH_ID,
            "searchQuery": query,
            "maxResults": self.max_results,
        }
        filters = self.filters()
        if filters:
            kwargs["filters"] = filters
        with self._lock:
            self.searched += 1
        try:
            response = invoke(**kwargs)
        except Exception as exc:
            code = _error_code(exc)
            if code in CONFIG_FAULTS:
                self._trip(code)
                return WebSearchOutcome(
                    query, "error", error="web_search_unavailable", error_code=code
                )
            if self._log is not None:
                self._log.warning("web search failed for a query", extra={"error_code": code})
            reason = "throttled" if code == "ThrottlingException" else "search_error"
            return WebSearchOutcome(query, "error", error=reason, error_code=code)

        results: list[SearchResult] = []
        neutralized = 0
        for raw in (response or {}).get("results") or []:
            if not isinstance(raw, dict):
                continue
            url = _http_url(raw.get("url"))
            title = " ".join(str(raw.get("title") or "").split())[:MAX_TITLE_CHARS]
            text = str(raw.get("text") or "")[:MAX_TEXT_CHARS]
            safe_title, safe_text = neutralize(title), neutralize(text)
            if safe_title != title or safe_text != text:
                neutralized += 1
            results.append(
                SearchResult(
                    rank=len(results) + 1,
                    url=url,
                    title=safe_title or None,
                    published_at=_iso(raw.get("publishedAt")),
                    domain=_domain_of(url) if url else None,
                    text=safe_text,
                )
            )
        return WebSearchOutcome(
            query, "ok", results=results[: self.max_results], neutralized=neutralized
        )

    def search_many(self, queries: list[str], concurrency: int = 2) -> list[WebSearchOutcome]:
        """Every query, in input order, at most *concurrency* at once (1-10)."""
        if not 1 <= int(concurrency) <= 10:
            raise ValueError("concurrency must be between 1 and 10")
        if not queries:
            return []
        if int(concurrency) == 1 or len(queries) == 1:
            return [self.search(q) for q in queries]
        with ThreadPoolExecutor(max_workers=int(concurrency)) as pool:
            return list(pool.map(self.search, queries))
