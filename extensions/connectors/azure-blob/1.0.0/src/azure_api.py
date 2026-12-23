"""The Azure Blob REST API, read-only, over HTTPS with ``requests`` and no Azure library.

Three calls on one container:

* ``list_page``: List Blobs, up to 1,000 current blobs in name order, and the next marker
  (the answer is XML; see :func:`parse_listing` for how it is read);
* ``get_properties``: Get Blob Properties (a ``HEAD``): size, ``ETag``, version id,
  ``Content-MD5``, blob type, access tier, ``Last-Modified``, content type; 404 is ``None``;
* ``read``: Get Blob of one range (``x-ms-range``), pinned to a version id when the blob has
  one, else to its ``ETag`` with ``If-Match``; 404 or 412 means that version is gone.

Every call carries ``x-ms-version`` (:data:`X_MS_VERSION`) and a bearer token from
:class:`azure_auth.AzureAuth`. A blob name is percent-encoded one path segment at a time (UTF-8;
``/`` stays a separator), as Azure's naming page asks: "Reserved URL characters must be
properly escaped"
(https://learn.microsoft.com/en-us/rest/api/storageservices/naming-and-referencing-containers--blobs--and-metadata).

Failures: a 401 makes the auth forget its token and the call is tried once more; a second 401
is :class:`SignInLost`. 429, 500, 502, 503 and 504 (with ``Retry-After``) and network errors are
retried with jittered back-off, then :class:`StoreUnavailable`. A 403 is :class:`StoreRefused`
with Azure's own error code (``x-ms-error-code``).

Never logged or put in an error: blob bytes, tokens, response bodies.
"""

from __future__ import annotations

import base64
import random
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, unquote

from shared_utilities.checksum import Checksum
from shared_utilities.copy_worker.errors import (
    ObjectGone,
    SignInLost,
    StoreError,
    StoreRefused,
    StoreUnavailable,
)

#: The pinned service version (a date Azure documents). Bearer tokens need 2017-11-09 or later;
#: ``VersionId`` in a listing needs 2019-12-12 or later.
X_MS_VERSION = "2024-11-04"
LIST_PAGE = 1000
TIMEOUT_SECONDS = 30
RETRY_DELAYS = (1.0, 2.0, 4.0, 8.0)
MAX_RETRY_AFTER_SECONDS = 30.0
#: The most bytes of one listing page read (1,000 names of up to 1,024 bytes, each with its
#: properties, is well under this).
MAX_LISTING_BYTES = 16 * 1024 * 1024
BLOB_HOST = "{account}.blob.core.windows.net"

BLOCK_BLOB = "BlockBlob"
PAGE_BLOB = "PageBlob"
APPEND_BLOB = "AppendBlob"
ARCHIVE_TIER = "Archive"
#: Azure's name limit, and the S3 key limit the copy must also fit (bytes of UTF-8).
MAX_NAME_BYTES = 1024


def encode_name(name: str) -> str:
    """A blob name for a URL path: each segment percent-encoded (UTF-8), ``/`` kept."""
    return "/".join(quote(segment, safe="") for segment in name.split("/"))


def md5_hex(value: str | None) -> str | None:
    """``Content-MD5`` (base64 of 16 bytes) as 32 lowercase hex characters, or ``None`` when
    absent or not 16 bytes."""
    if not value:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return None
    return raw.hex() if len(raw) == 16 else None


def iso_time(value: str | None) -> str | None:
    """An HTTP date (``Sat, 19 Dec 2026 01:02:03 GMT``) as ISO 8601 UTC, or ``None``."""
    if not value:
        return None
    try:
        stamp = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def unquote_etag(value: str | None) -> str:
    """An entity tag without its quotes (a header has them, the listing's XML does not)."""
    return (value or "").strip().strip('"')


class BlobFacts:
    """What Azure says about one blob, before the store turns it into the worker's facts."""

    __slots__ = (
        "access_tier",
        "blob_type",
        "checksum",
        "content_type",
        "etag",
        "is_directory",
        "modified",
        "name",
        "size",
        "version_id",
    )

    def __init__(
        self,
        *,
        name: str,
        etag: str,
        size: int,
        version_id: str | None = None,
        checksum: Checksum | None = None,
        blob_type: str = BLOCK_BLOB,
        access_tier: str | None = None,
        modified: str | None = None,
        content_type: str | None = None,
        is_directory: bool = False,
    ) -> None:
        self.name = name
        self.etag = etag
        self.size = size
        self.version_id = version_id
        self.checksum = checksum
        self.blob_type = blob_type
        self.access_tier = access_tier
        self.modified = modified
        self.content_type = content_type
        self.is_directory = is_directory


def _text(parent: ET.Element, tag: str) -> str | None:
    found = parent.find(tag)
    if found is None or found.text is None:
        return None
    return found.text.strip() or None


def parse_listing(data: bytes) -> tuple[list[BlobFacts], str | None]:
    """The blobs of one List Blobs page and its ``NextMarker`` (``None`` at the end).

    The page is untrusted XML. It is refused, before parsing, when it is not UTF-8, holds a
    NUL, or holds any ``<!`` that is not a comment or a CDATA section (so no DOCTYPE and no
    entity declaration: nothing for a billion-laughs or external-entity attack to use). The
    caller has bounded its size. A page that is not well formed, or a blob that lacks its
    name, ``Etag`` or ``Content-Length``, is a :class:`StoreError` (``LISTING_MALFORMED``),
    never a partial answer.
    """
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise StoreError("The listing is not UTF-8", code="LISTING_MALFORMED") from None
    if "\x00" in text:
        raise StoreError("The listing holds a NUL", code="LISTING_MALFORMED")
    lowered = text.lower()
    start = 0
    while True:
        at = lowered.find("<!", start)
        if at < 0:
            break
        if not (lowered.startswith("<!--", at) or lowered.startswith("<![cdata[", at)):
            raise StoreError("The listing holds a DOCTYPE or entity", code="LISTING_UNSAFE")
        start = at + 2
    try:
        root = ET.fromstring(data)  # noqa: S314 - checked above: no DTD, no entity
    except ET.ParseError:
        raise StoreError("The listing is not well formed", code="LISTING_MALFORMED") from None
    if root.tag != "EnumerationResults":
        raise StoreError("The listing is not a blob listing", code="LISTING_MALFORMED")
    blobs: list[BlobFacts] = []
    container = root.find("Blobs")
    for item in container.findall("Blob") if container is not None else []:
        blobs.append(_blob_of(item))
    marker = _text(root, "NextMarker")
    return blobs, marker


def _blob_of(item: ET.Element) -> BlobFacts:
    name_node = item.find("Name")
    props = item.find("Properties")
    if name_node is None or name_node.text is None or props is None:
        raise StoreError("A listed blob has no name", code="LISTING_MALFORMED")
    name = name_node.text
    if name_node.get("Encoded") == "true":
        try:
            name = unquote(name, errors="strict")
        except UnicodeDecodeError:
            raise StoreError("A listed blob name is not UTF-8", code="LISTING_MALFORMED") from None
    etag = unquote_etag(_text(props, "Etag"))
    length = _text(props, "Content-Length")
    if not name or not etag or length is None or not length.isdigit():
        raise StoreError("A listed blob lacks its facts", code="LISTING_MALFORMED")
    return BlobFacts(
        name=name,
        etag=etag,
        size=int(length),
        version_id=_text(item, "VersionId"),
        checksum=_md5(_text(props, "Content-MD5")),
        blob_type=_text(props, "BlobType") or BLOCK_BLOB,
        access_tier=_text(props, "AccessTier"),
        modified=iso_time(_text(props, "Last-Modified")),
        content_type=_text(props, "Content-Type"),
        is_directory=(_text(props, "ResourceType") or "").lower() == "directory",
    )


def _md5(value: str | None) -> Checksum | None:
    hexed = md5_hex(value)
    return Checksum("md5", hexed) if hexed else None


def facts_from_headers(name: str, headers: Any) -> BlobFacts:
    """A Get Blob Properties answer as :class:`BlobFacts`."""
    etag = unquote_etag(headers.get("ETag"))
    length = headers.get("Content-Length")
    if not etag or length is None or not str(length).isdigit():
        raise StoreError("The blob's properties lack their facts", code="PROPERTIES_MALFORMED")
    return BlobFacts(
        name=name,
        etag=etag,
        size=int(length),
        version_id=(headers.get("x-ms-version-id") or None),
        checksum=_md5(headers.get("Content-MD5")),
        blob_type=headers.get("x-ms-blob-type") or BLOCK_BLOB,
        access_tier=headers.get("x-ms-access-tier") or None,
        modified=iso_time(headers.get("Last-Modified")),
        content_type=headers.get("Content-Type") or None,
        is_directory=str(headers.get("x-ms-meta-hdi_isfolder") or "").lower() == "true",
    )


class AzureApi:
    """One container's read-only calls. ``auth`` has ``token()`` and ``invalidate()``;
    ``session`` has ``request(method, url, **kw)`` (a ``requests.Session`` or a fake)."""

    def __init__(
        self,
        auth: Any,
        account: str,
        container: str,
        *,
        session: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._auth = auth
        self.account = account
        self.container = container
        self._session = session
        self._sleep = sleep
        self._base = f"https://{BLOB_HOST.format(account=account)}"

    def _http(self) -> Any:
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    # ------------------------------------------------------------------ plumbing

    def _container_url(self) -> str:
        return f"{self._base}/{quote(self.container, safe='')}"

    def _blob_url(self, name: str) -> str:
        return f"{self._container_url()}/{encode_name(name)}"

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        stream: bool = False,
        ok: tuple[int, ...] = (200, 206, 404),
    ) -> Any:
        """One call with the retry rules. Answers a response whose status is in ``ok``; any
        other outcome is an error."""
        refreshed = False
        attempt = 0
        while True:
            try:
                response = self._http().request(
                    method,
                    url,
                    params=params,
                    headers={
                        "Authorization": f"Bearer {self._auth.token()}",
                        "x-ms-version": X_MS_VERSION,
                        **(headers or {}),
                    },
                    timeout=TIMEOUT_SECONDS,
                    stream=stream,
                )
            except (SignInLost, StoreUnavailable):
                raise
            except Exception as exc:  # network error: back off, then unavailable
                if attempt >= len(RETRY_DELAYS):
                    raise StoreUnavailable(
                        "Blob Storage did not answer", code=type(exc).__name__[:80]
                    ) from None
                self._pause(attempt, None)
                attempt += 1
                continue
            status = response.status_code
            if status in ok:
                return response
            if status == 401:
                response.close()
                if refreshed:
                    raise SignInLost(
                        "Blob Storage refused the token", status=401, code="UNAUTHENTICATED"
                    )
                refreshed = True
                self._auth.invalidate()
                continue
            if status in (429, 500, 502, 503, 504):
                retry_after = response.headers.get("Retry-After") if response.headers else None
                response.close()
                if attempt >= len(RETRY_DELAYS):
                    raise StoreUnavailable(
                        "Blob Storage kept failing", status=status, code=f"HTTP_{status}"
                    )
                self._pause(attempt, retry_after)
                attempt += 1
                continue
            code = (response.headers.get("x-ms-error-code") if response.headers else None) or ""
            response.close()
            raise StoreRefused(
                "Blob Storage refused the request",
                status=status,
                code=code[:80] or f"HTTP_{status}",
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

    def get_properties(self, name: str) -> BlobFacts | None:
        """The blob's facts, or ``None`` when it is not there."""
        response = self._send("HEAD", self._blob_url(name), ok=(200, 404))
        try:
            if response.status_code == 404:
                return None
            return facts_from_headers(name, response.headers)
        finally:
            response.close()

    def list_page(
        self, marker: str | None, *, page_size: int = LIST_PAGE
    ) -> tuple[list[BlobFacts], str | None]:
        params: dict[str, Any] = {
            "restype": "container",
            "comp": "list",
            "maxresults": page_size,
        }
        if marker:
            params["marker"] = marker
        response = self._send(
            "GET", self._container_url(), params=params, stream=True, ok=(200, 404)
        )
        try:
            if response.status_code == 404:
                raise StoreRefused(
                    "The container was not found", status=404, code="CONTAINER_NOT_FOUND"
                )
            data = _bounded(response)
        finally:
            response.close()
        return parse_listing(data)

    def read(self, name: str, version: tuple[str, str], start: int, end: int) -> Any:
        """The response for bytes ``[start, end)`` of exactly the pinned version (stream it,
        and close it). ``version`` is ``("versionid", id)`` or ``("etag", etag)``. Raises
        :class:`ObjectGone` when Azure no longer has that version (404, or 412 for an ETag
        that no longer matches)."""
        kind, value = version
        headers = {"x-ms-range": f"bytes={start}-{end - 1}"}
        params: dict[str, Any] | None = None
        if kind == "versionid":
            params = {"versionid": value}
        else:
            headers["If-Match"] = f'"{value}"'
        response = self._send(
            "GET",
            self._blob_url(name),
            params=params,
            headers=headers,
            stream=True,
            ok=(200, 206, 404, 412),
        )
        if response.status_code in (404, 412):
            response.close()
            raise ObjectGone(
                "the blob version is gone", status=response.status_code, code="BLOB_CHANGED"
            )
        return response


def _bounded(response: Any) -> bytes:
    """The body of a response, refused above :data:`MAX_LISTING_BYTES`."""
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_content(chunk_size=65536):
        size += len(chunk)
        if size > MAX_LISTING_BYTES:
            raise StoreError("The listing is too large", code="LISTING_TOO_LARGE")
        chunks.append(chunk)
    return b"".join(chunks)
