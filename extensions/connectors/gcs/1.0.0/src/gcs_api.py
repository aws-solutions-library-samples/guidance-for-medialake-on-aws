"""The Cloud Storage JSON API, read-only, over HTTPS with ``requests`` and no Google library.

Four calls:

* ``get_object``: one object's facts (``generation``, ``size``, ``crc32c``, ``updated``,
  ``contentType``), live version only; 404 is ``None``;
* ``list_page``: up to 1,000 live objects of the bucket in name order, and the next page's
  token;
* ``read``: the bytes of one pinned generation by ``Range`` (``alt=media``); a 404 means the
  generation is gone;
* the sign-in is :class:`gcs_auth.GcsAuth`'s.

Every object name is URL-encoded as one path segment (a ``/`` in a name is ``%2F``).

Failures: a 401 makes the auth forget its token and the call is tried once more; a second
401 is :class:`SignInLost`. 429 (with ``Retry-After``), 5xx and network errors are retried
with jittered back-off, then :class:`StoreUnavailable`. A 403 is :class:`StoreRefused`.

Never logged or put in an error: object bytes, tokens, signed requests, response bodies.
"""

from __future__ import annotations

import base64
import random
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from shared_utilities.checksum import Checksum
from shared_utilities.copy_worker.errors import (
    ObjectGone,
    SignInLost,
    StoreRefused,
    StoreUnavailable,
)
from shared_utilities.copy_worker.store import ObjectFacts

API = "https://storage.googleapis.com/storage/v1"
LIST_PAGE = 1000
TIMEOUT_SECONDS = 30
RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0)
MAX_RETRY_AFTER_SECONDS = 30.0
OBJECT_FIELDS = "name,generation,size,crc32c,updated,contentType"


def crc32c_hex(value: str | None) -> str | None:
    """Google's CRC32C (4 bytes, big-endian, base64) as the 8 lowercase hex characters the
    copy engine compares; ``None`` when absent or not 4 bytes."""
    if not value:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    return raw.hex() if len(raw) == 4 else None


def facts_of(item: dict[str, Any]) -> ObjectFacts:
    """An ``objects`` resource as :class:`ObjectFacts`."""
    crc = crc32c_hex(item.get("crc32c"))
    return ObjectFacts(
        name=str(item["name"]),
        version=str(item["generation"]),
        size=int(item.get("size") or 0),
        checksum=Checksum("crc32c", crc) if crc else None,
        modified=item.get("updated"),
        content_type=item.get("contentType"),
    )


class GcsApi:
    """One bucket's read-only calls. ``auth`` has ``token()`` and ``invalidate()``;
    ``session`` has ``request(method, url, **kw)`` (a ``requests.Session`` or a fake)."""

    def __init__(
        self,
        auth: Any,
        bucket: str,
        *,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._auth = auth
        self.bucket = bucket
        self._session = session
        self._sleep = sleep

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    # ------------------------------------------------------------------ plumbing

    def _object_url(self, name: str) -> str:
        return f"{API}/b/{quote(self.bucket, safe='')}/o/{quote(name, safe='')}"

    def _send(
        self,
        url: str,
        *,
        params: dict[str, Any],
        headers: dict[str, str] | None = None,
        stream: bool = False,
    ) -> Any:
        """One GET with the retry rules. Answers a response with status 200, 206 or 404; any
        other outcome is an error."""
        refreshed = False
        attempt = 0
        while True:
            try:
                response = self._http().request(
                    "GET",
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {self._auth.token()}", **(headers or {})},
                    timeout=TIMEOUT_SECONDS,
                    stream=stream,
                )
            except SignInLost:
                raise
            except StoreUnavailable:
                raise
            except Exception as exc:  # network error: back off, then unavailable
                if attempt >= len(RETRY_DELAYS):
                    raise StoreUnavailable(
                        "Cloud Storage did not answer", code=type(exc).__name__[:80]
                    ) from None
                self._pause(attempt, None)
                attempt += 1
                continue
            status = response.status_code
            if status in (200, 206, 404):
                return response
            if status == 401:
                response.close()
                if refreshed:
                    raise SignInLost(
                        "Cloud Storage refused the token", status=401, code="UNAUTHENTICATED"
                    )
                refreshed = True
                self._auth.invalidate()
                continue
            if status in (429, 500, 502, 503, 504):
                retry_after = response.headers.get("Retry-After") if response.headers else None
                response.close()
                if attempt >= len(RETRY_DELAYS):
                    raise StoreUnavailable(
                        "Cloud Storage kept failing", status=status, code=f"HTTP_{status}"
                    )
                self._pause(attempt, retry_after)
                attempt += 1
                continue
            response.close()
            raise StoreRefused(
                "Cloud Storage refused the request", status=status, code=f"HTTP_{status}"
            )

    def _pause(self, attempt: int, retry_after: Any) -> None:
        wait = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
        try:
            if retry_after is not None:
                wait = max(wait, min(float(retry_after), MAX_RETRY_AFTER_SECONDS))
        except (TypeError, ValueError):
            pass
        self._sleep(wait * (1 + random.random() / 2))  # noqa: S311 - jitter, not security

    # ------------------------------------------------------------------ calls

    def get_object(self, name: str) -> ObjectFacts | None:
        response = self._send(self._object_url(name), params={"fields": OBJECT_FIELDS})
        try:
            if response.status_code == 404:
                return None
            return facts_of(response.json())
        finally:
            response.close()

    def list_page(
        self, token: str | None, *, page_size: int = LIST_PAGE
    ) -> tuple[list[ObjectFacts], str | None]:
        params: dict[str, Any] = {
            "maxResults": page_size,
            "fields": f"items({OBJECT_FIELDS}),nextPageToken",
        }
        if token:
            params["pageToken"] = token
        response = self._send(f"{API}/b/{quote(self.bucket, safe='')}/o", params=params)
        try:
            if response.status_code == 404:
                raise StoreRefused("The bucket was not found", status=404, code="BUCKET_NOT_FOUND")
            payload = response.json()
        finally:
            response.close()
        items = [facts_of(item) for item in payload.get("items") or []]
        following = payload.get("nextPageToken")
        return items, (str(following) if following else None)

    def read(self, name: str, generation: str, start: int, end: int) -> Any:
        """The response for bytes ``[start, end)`` of exactly ``generation`` (stream it,
        and close it). Raises :class:`ObjectGone` when Google no longer has the generation."""
        response = self._send(
            self._object_url(name),
            params={"alt": "media", "generation": generation},
            headers={"Range": f"bytes={start}-{end - 1}"},
            stream=True,
        )
        if response.status_code == 404:
            response.close()
            raise ObjectGone("the generation is gone", status=404, code="GENERATION_GONE")
        return response
