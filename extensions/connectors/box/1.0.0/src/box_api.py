"""Box API v2.0 client.

Design points (see the Box connector design and decisions R1.16, R2.17):

* Auth is injected. ``token_provider()`` returns the current access token; on a 401 the
  client calls ``on_unauthorized()`` once (the integrations service refreshes the token)
  and retries. A second 401 for the same call raises ``BoxSignInLost``. The client never
  refreshes a token itself and never logs or stores one.
* A per-client sliding-window limiter caps calls per minute. The worker gives each container
  its share of the connector's total (``Settings.calls_per_container``).
* 429 honours ``Retry-After`` then adds jitter; 5xx and network errors back off with
  jitter, all bounded.
* Downloads follow the 302 only to ``https`` hosts on an allowlist and never send the
  Authorization header to the redirect host.

HTTP uses ``requests`` directly, the way the TAMS connector reads media: the shared
``HttpClient`` returns whole, buffered responses and has no hook to control redirects per
hop, which the download path needs for the allowlist and for dropping the Authorization
header. Tests inject a fake ``session`` with a ``request`` method.
"""

from __future__ import annotations

import random
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import scope
from box_errors import (
    BoxBadRequest,
    BoxBlockedByPolicy,
    BoxDownloadNotReady,
    BoxError,
    BoxGone,
    BoxNoAccess,
    BoxNotFound,
    BoxRangeNotSatisfiable,
    BoxRateLimited,
    BoxRedirectRefused,
    BoxServerError,
    BoxSignInLost,
)

API_BASE = "https://api.box.com/2.0"
DEFAULT_CALLS_PER_MINUTE = 600
FOLDER_PAGE_LIMIT = 1000
EVENTS_PAGE_LIMIT = 500

# Box serves file bytes from dl.boxcloud.com (and public.boxcloud.com for shared/public
# content). Anything else is refused. Entries starting with "." match any subdomain.
DEFAULT_DOWNLOAD_HOST_SUFFIXES: tuple[str, ...] = (".boxcloud.com",)

ITEM_FIELDS = (
    "id,type,name,size,sha1,etag,sequence_id,file_version,modified_at,item_status,"
    "path_collection,description,owned_by"
)
LIST_FIELDS = "id,type,name,size,sha1,etag,sequence_id,file_version,modified_at,item_status"

_BLOCKED_CODES = frozenset({"forbidden_by_policy", "blocked_by_shield_information_barrier"})
_REDIRECTS = (301, 302, 303, 307, 308)


def _retry_after_seconds(headers: Any) -> float | None:
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None  # Box sends seconds; an HTTP-date form is treated as absent


class RateLimiter:
    """Sliding 60 s window: at most ``calls_per_minute`` acquisitions per window."""

    def __init__(
        self,
        calls_per_minute: int,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if calls_per_minute < 1:
            raise ValueError("calls_per_minute must be at least 1")
        self._cap = calls_per_minute
        self._clock = clock
        self._sleep = sleep
        self._stamps: deque[float] = deque()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                while self._stamps and now - self._stamps[0] >= 60.0:
                    self._stamps.popleft()
                if len(self._stamps) < self._cap:
                    self._stamps.append(now)
                    return
                wait = 60.0 - (now - self._stamps[0])
            self._sleep(max(wait, 0.001))


@dataclass
class EventPage:
    events: list[dict]
    next_stream_position: str
    chunk_size: int


@dataclass
class EventDeduper:
    """Remembers the last ``capacity`` event ids so repeated events are dropped."""

    capacity: int = 10_000
    _seen: OrderedDict[str, None] = field(default_factory=OrderedDict)

    def fresh(self, events: list[dict]) -> list[dict]:
        out = []
        for event in events:
            event_id = event.get("event_id")
            if event_id is not None:
                if event_id in self._seen:
                    continue
                self._seen[event_id] = None
                if len(self._seen) > self.capacity:
                    self._seen.popitem(last=False)
            out.append(event)
        return out


class BoxClient:
    def __init__(
        self,
        token_provider: Callable[[], str],
        on_unauthorized: Callable[[], None],
        *,
        calls_per_minute: int = DEFAULT_CALLS_PER_MINUTE,
        session: Any | None = None,
        base_url: str = API_BASE,
        download_host_suffixes: tuple[str, ...] = DEFAULT_DOWNLOAD_HOST_SUFFIXES,
        timeout: float = 30.0,
        max_retries: int = 4,
        max_retry_after: float = 300.0,
        backoff_base: float = 0.5,
        backoff_cap: float = 30.0,
        max_redirects: int = 3,
        max_not_ready: int = 5,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: Callable[[], float] = random.random,
    ) -> None:
        if session is None:
            import requests  # deferred so the pure helpers need no network stack

            session = requests.Session()
        self._token_provider = token_provider
        self._on_unauthorized = on_unauthorized
        self._session = session
        self._base = base_url.rstrip("/")
        self._suffixes = tuple(s.lower() for s in download_host_suffixes)
        self._timeout = timeout
        self._max_retries = max_retries
        self._max_retry_after = max_retry_after
        self._backoff_base = backoff_base
        self._backoff_cap = backoff_cap
        self._max_redirects = max_redirects
        self._max_not_ready = max_not_ready
        self._sleep = sleep
        self._rng = rng
        self._limiter = RateLimiter(calls_per_minute, clock=clock, sleep=sleep)

    # ------------------------------------------------------------------ transport

    def _backoff(self, attempt: int) -> float:
        ceiling = min(self._backoff_cap, self._backoff_base * (2**attempt))
        return ceiling * (0.5 + 0.5 * self._rng())

    @staticmethod
    def _error_for(resp: Any) -> BoxError:
        status = resp.status_code
        code = request_id = None
        message = f"Box returned HTTP {status}"
        try:
            body = resp.json()
            if isinstance(body, dict):
                code = body.get("code")
                request_id = body.get("request_id")
                if body.get("message"):
                    message = f"Box returned HTTP {status}: {body['message']}"
        except Exception:  # non-JSON error body
            pass
        kw = {"status": status, "code": code, "request_id": request_id}
        if status == 404:
            return BoxNotFound(message, **kw)
        if status == 403:
            if code in _BLOCKED_CODES:
                return BoxBlockedByPolicy(message, **kw)
            return BoxNoAccess(message, **kw)
        if status == 410:
            return BoxGone(message, **kw)
        if status == 416:
            return BoxRangeNotSatisfiable(message, **kw)
        if 400 <= status < 500:
            return BoxBadRequest(message, **kw)
        return BoxServerError(message, **kw)

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        json: Any = None,
        headers: dict | None = None,
        stream: bool = False,
        authenticated: bool = True,
        accept: tuple[int, ...] = (),
    ) -> Any:
        """One logical call: limiter, auth, 401 refresh, 429/5xx/network retries.

        Returns the response for any 2xx or any status in ``accept`` (302 and 202 on
        downloads); otherwise raises a typed error.
        """
        refreshed = False
        attempt = 0
        while True:
            self._limiter.acquire()
            hdrs = dict(headers or {})
            if authenticated:
                hdrs["Authorization"] = f"Bearer {self._token_provider()}"
            try:
                resp = self._session.request(
                    method,
                    url,
                    params=params,
                    json=json,
                    headers=hdrs,
                    stream=stream,
                    allow_redirects=False,
                    timeout=self._timeout,
                )
            except Exception as exc:  # requests.RequestException and socket errors
                if attempt >= self._max_retries:
                    raise BoxServerError(f"Box request failed: {type(exc).__name__}") from None
                self._sleep(self._backoff(attempt))
                attempt += 1
                continue

            status = resp.status_code
            if 200 <= status < 300 or status in accept:
                return resp

            if status == 401 and authenticated:
                resp.close()
                if refreshed:
                    raise BoxSignInLost(
                        "Box rejected the refreshed token; the user must reconnect Box.",
                        status=401,
                    )
                refreshed = True
                self._on_unauthorized()
                continue

            if status == 429:
                retry_after = _retry_after_seconds(resp.headers)
                err = self._error_for(resp)
                resp.close()
                too_long = retry_after is not None and retry_after > self._max_retry_after
                if too_long or attempt >= self._max_retries:
                    raise BoxRateLimited(
                        "Box rate limit persisted.",
                        retry_after=retry_after,
                        status=429,
                        request_id=err.request_id,
                    )
                if retry_after is not None:
                    self._sleep(retry_after + self._rng())  # honour it, then 0-1 s jitter
                else:
                    self._sleep(self._backoff(attempt))
                attempt += 1
                continue

            err = self._error_for(resp)
            resp.close()
            if status >= 500 and attempt < self._max_retries:
                self._sleep(self._backoff(attempt))
                attempt += 1
                continue
            raise err

    def _json(self, method: str, path: str, **kw: Any) -> Any:
        resp = self._send(method, f"{self._base}{path}", **kw)
        try:
            if resp.status_code == 204:
                return None
            return resp.json()
        finally:
            resp.close()

    # ------------------------------------------------------------------ reads

    def get_me(self) -> dict:
        return self._json("GET", "/users/me")

    def get_folder(self, folder_id: str, fields: str = "id,type,name,path_collection") -> dict:
        return self._json("GET", f"/folders/{folder_id}", params={"fields": fields})

    def iter_folder_items(
        self, folder_id: str, fields: str = LIST_FIELDS, limit: int = FOLDER_PAGE_LIMIT
    ) -> Iterator[dict]:
        """Every entry in a folder, using marker pagination. Web links are included;
        see ``box_urls.is_web_link``."""
        marker: str | None = None
        while True:
            params: dict[str, Any] = {"usemarker": "true", "limit": limit, "fields": fields}
            if marker:
                params["marker"] = marker
            page = self._json("GET", f"/folders/{folder_id}/items", params=params)
            yield from page.get("entries", [])
            marker = page.get("next_marker")
            if not marker:
                return

    def list_folder_page(
        self,
        folder_id: str,
        marker: str | None = None,
        *,
        fields: str = LIST_FIELDS,
        limit: int = FOLDER_PAGE_LIMIT,
    ) -> tuple[list[dict], str | None]:
        """One page of a folder, from ``marker`` (``None`` for the first): ``(entries,
        next marker or None)``. A caller that saves the marker resumes a walk."""
        params: dict[str, Any] = {"usemarker": "true", "limit": limit, "fields": fields}
        if marker:
            params["marker"] = marker
        page = self._json("GET", f"/folders/{folder_id}/items", params=params)
        return list(page.get("entries", [])), (page.get("next_marker") or None)

    def get_file(self, file_id: str, fields: str = ITEM_FIELDS) -> dict:
        return self._json("GET", f"/files/{file_id}", params={"fields": fields})

    # ------------------------------------------------------------------ events

    def get_events(self, stream_position: str = "now", limit: int = EVENTS_PAGE_LIMIT) -> EventPage:
        """One page of the signed-in user's change stream.

        ``stream_position="now"`` returns no events and the latest position, used to
        start following. Otherwise pass the previous ``next_stream_position``.
        """
        body = self._json(
            "GET",
            "/events",
            params={
                "stream_type": "changes",
                "stream_position": str(stream_position),
                "limit": limit,
            },
        )
        entries = list(body.get("entries", []))
        return EventPage(
            events=entries,
            next_stream_position=str(body.get("next_stream_position", stream_position)),
            chunk_size=int(body.get("chunk_size", len(entries))),
        )

    def poll_events(
        self, stream_position: str, deduper: EventDeduper, *, max_pages: int = 100
    ) -> tuple[list[dict], str]:
        """Read pages until one comes back empty or ``max_pages`` is reached.

        Returns (events not seen before, position to save). ``deduper`` drops the events
        Box repeats across and within pages.
        """
        collected: list[dict] = []
        position = stream_position
        for _ in range(max_pages):
            page = self.get_events(position)
            position = page.next_stream_position
            collected.extend(deduper.fresh(page.events))
            if page.chunk_size == 0 or not page.events:
                break
        return collected, position

    # ------------------------------------------------------------------ webhooks

    def create_webhook(
        self, target_id: str, address: str, triggers: list[str], target_type: str = "folder"
    ) -> dict:
        """Create a webhook. Box refuses one on the root folder (``0``), so this refuses it
        before any call: a root watch stays on the change list (``scope.can_have_webhook``)."""
        if target_type == "folder" and not scope.can_have_webhook(str(target_id)):
            raise BoxBadRequest("Box allows no webhook on the root folder", status=400)
        return self._json(
            "POST",
            "/webhooks",
            json={
                "target": {"id": str(target_id), "type": target_type},
                "address": address,
                "triggers": triggers,
            },
        )

    def get_webhook(self, webhook_id: str) -> dict:
        return self._json("GET", f"/webhooks/{webhook_id}")

    def update_webhook(self, webhook_id: str, **changes: Any) -> dict:
        """``changes`` are Box fields: ``address``, ``triggers``, ``target``."""
        return self._json("PUT", f"/webhooks/{webhook_id}", json=changes)

    def delete_webhook(self, webhook_id: str) -> None:
        self._json("DELETE", f"/webhooks/{webhook_id}")

    def iter_webhooks(self, limit: int = 200) -> Iterator[dict]:
        marker: str | None = None
        while True:
            params: dict[str, Any] = {"limit": limit}
            if marker:
                params["marker"] = marker
            page = self._json("GET", "/webhooks", params=params)
            yield from page.get("entries", [])
            marker = page.get("next_marker")
            if not marker:
                return

    # ------------------------------------------------------------------ downloads

    def _host_allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme != "https" or parts.username or parts.password:
            return False
        if parts.port not in (None, 443):
            return False
        return any(host.endswith(s) and len(host) > len(s) for s in self._suffixes)

    def download(
        self,
        file_id: str,
        *,
        version_id: str | None = None,
        byte_range: tuple[int, int] | None = None,
    ) -> Any:
        """Open the file content as a streaming response (the caller closes it).

        ``byte_range`` is an inclusive ``(first, last)`` pair sent as ``Range``. The 302
        is followed only to allowlisted ``https`` hosts, without the Authorization
        header. A 202 waits ``Retry-After`` seconds, bounded.
        """
        headers: dict[str, str] = {}
        if byte_range is not None:
            headers["Range"] = f"bytes={byte_range[0]}-{byte_range[1]}"
        params = {"version": version_id} if version_id else None
        url = f"{self._base}/files/{file_id}/content"
        authenticated = True
        redirects = 0
        not_ready = 0
        while True:
            resp = self._send(
                "GET",
                url,
                params=params if authenticated else None,
                headers=headers,
                stream=True,
                authenticated=authenticated,
                accept=(202, *_REDIRECTS),
            )
            status = resp.status_code
            if status in _REDIRECTS:
                location = resp.headers.get("Location")
                resp.close()
                if not location:
                    raise BoxServerError("Box redirect had no Location.", status=status)
                if redirects >= self._max_redirects:
                    raise BoxRedirectRefused("Too many download redirects.", status=status)
                target = urljoin(url, location)
                if not self._host_allowed(target):
                    # Never echo the URL: it is a bearer link.
                    raise BoxRedirectRefused(
                        "Download redirect points outside the Box download hosts.",
                        status=status,
                    )
                redirects += 1
                url = target
                authenticated = False  # never send the token to the redirect host
                continue
            if status == 202:
                wait = _retry_after_seconds(resp.headers)
                resp.close()
                if not_ready >= self._max_not_ready:
                    raise BoxDownloadNotReady("Box file is not ready to download.", status=202)
                self._sleep(min(wait if wait is not None else 1.0, self._max_retry_after))
                not_ready += 1
                continue
            return resp
