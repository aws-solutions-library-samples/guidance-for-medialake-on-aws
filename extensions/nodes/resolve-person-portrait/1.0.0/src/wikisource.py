"""The Wikidata + Wikimedia Commons client, and why it is not ``ctx.http``.

## Never ``ctx.http`` for a third party

``ctx.http`` SigV4-signs **every** request for ``execute-api`` and attaches an
``X-Source-Service: pipeline-node`` header. Pointing it at ``wikidata.org`` would
send an AWS ``Authorization`` header — containing the access key id and a
signature derived from the node's role credentials — to a server outside the
account. The signature is scoped to ``execute-api`` and would not authorize
anything there, so this is not an exploitable credential leak, but transmitting
any part of a role's signing material to a third party is not something to do by
accident. ``ctx.http`` stays for the Media Lake API; this module is stdlib
``urllib`` and signs nothing.

## Wikimedia's rules, which are enforced and not advisory

* **A descriptive User-Agent is mandatory.** Wikimedia blocks generic and absent
  agents. ``WIKI_USER_AGENT`` overrides the default so an operator can put their
  own contact address in it, which is what the policy actually asks for.
* **429 happens.** Observed during development against the live API after a
  handful of sequential requests. Retried with exponential backoff, honouring
  ``Retry-After`` when present; exhausting the retries is a transport fault and
  raises, because "we were rate-limited" must not be reported as "this person has
  no usable portrait".
* **Thumbnail widths are a fixed list.** A hand-built
  ``…/thumb/…/800px-Name.jpg`` URL now returns **400 Use thumbnail sizes listed
  on …**. Only the ``thumburl`` the API hands back may be fetched, which is why
  ``file_info`` returns it rather than composing one.

## Response size is bounded on purpose

``_read_capped`` stops at a byte ceiling instead of calling ``.read()``. The
target is a 2 MiB image, and an unbounded read from a third party into a Lambda
with a fixed memory profile is how a remote server chooses your failure mode.

"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

__all__ = [
    "COMMONS_API",
    "DEFAULT_USER_AGENT",
    "WIKIDATA_API",
    "FileInfo",
    "WikiClient",
    "WikiTransportError",
]

logger = logging.getLogger(__name__)

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
#: Wikidata's "default for all languages" label code. See :meth:`WikiClient.labels_for`.
_DEFAULT_LABEL_LANGUAGE = "mul"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"

#: Wikimedia's policy asks for a descriptive agent identifying the application and
#: a contact. Operators should override ``WIKI_USER_AGENT`` with their own address.
DEFAULT_USER_AGENT = (
    "MediaLake-PersonPortrait/1.0 "
    "(+https://github.com/aws-solutions-library-samples/guidance-for-media-lake-on-aws)"
)

#: Hard ceiling on any single response body. An image over this is refused by the
#: size policy anyway; the margin leaves room for an API JSON response.
_MAX_RESPONSE_BYTES = 8 * 1024 * 1024

#: Hosts whose bytes this module will fetch. The image URL comes from the Commons
#: API rather than from user input, but it is still a URL from a remote service
#: being handed to a fetcher, so the host is checked rather than trusted.
#:
#: BOTH entries are required, and discovering that took a live run. Wikimedia
#: serves **scaled derivatives from ``thumb.wikimedia.org``** and **originals from
#: ``upload.wikimedia.org``**, and which one ``imageinfo`` hands back depends on
#: the file: asking for a width at or above the original's returns the original on
#: ``upload``, while anything smaller returns a thumbnail on ``thumb``. With only
#: ``upload`` allowlisted, this node worked for *Alan Turing* — whose original is
#: 712px, below the 800 requested — and refused *Ada Lovelace*, *Grace Hopper* and
#: *Yann LeCun*, which is the kind of split that reads like a flaky node.
_IMAGE_HOSTS = frozenset({"upload.wikimedia.org", "thumb.wikimedia.org"})


class WikiTransportError(RuntimeError):
    """The external source could not be reached, or refused us.

    Distinct from a data outcome: raising this fails the run, because an
    unreachable source is an environment fault and reporting it as "no portrait
    found" would be a lie that looks like a clean result.
    """


@dataclass(frozen=True)
class FileInfo:
    """What Commons says about one file, including where to fetch a scaled copy."""

    filename: str
    #: The API-provided scaled URL. Never composed by hand — see the module doc.
    thumb_url: str
    #: The file's description page, which is the attribution target.
    description_url: str
    mime: str
    original_width: int
    original_height: int
    original_size: int
    extmetadata: dict[str, Any]


class WikiClient:
    """Read-only Wikidata/Commons access over stdlib HTTP.

    ``opener`` and ``sleep`` are injectable so the handler's tests exercise the
    real parsing and retry logic against canned responses, with no network.
    """

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        timeout: float = 15.0,
        max_retries: int = 3,
        opener: Any = None,
        sleep: Any = None,
    ) -> None:
        self.user_agent = user_agent or os.environ.get("WIKI_USER_AGENT") or DEFAULT_USER_AGENT
        self.timeout = timeout
        self.max_retries = max_retries
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep or time.sleep

    # -- transport ---------------------------------------------------------

    def _fetch(self, url: str, *, accept: str) -> bytes:
        """GET ``url``, retrying 429/5xx with backoff. Raises on exhaustion."""
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": accept,
                    # Asking for identity encoding keeps _read_capped's ceiling
                    # meaningful: a gzipped body would be counted compressed.
                    "Accept-Encoding": "identity",
                },
                method="GET",
            )
            try:
                with self._opener(request, timeout=self.timeout) as response:
                    return _read_capped(response, _MAX_RESPONSE_BYTES)
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code not in (429, 500, 502, 503, 504):
                    raise WikiTransportError(f"{_host(url)} returned HTTP {exc.code}") from exc
                delay = _retry_after(exc) or (0.5 * (2**attempt))
                logger.warning(
                    "wikisource: HTTP %s from %s, retrying in %.1fs (attempt %d/%d)",
                    exc.code,
                    _host(url),
                    delay,
                    attempt + 1,
                    self.max_retries,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last = exc
                delay = 0.5 * (2**attempt)
                logger.warning(
                    "wikisource: transport error from %s (%s), retrying in %.1fs",
                    _host(url),
                    type(exc).__name__,
                    delay,
                )
            if attempt < self.max_retries:
                self._sleep(delay)
        raise WikiTransportError(
            f"{_host(url)} unreachable after {self.max_retries + 1} attempts: {last}"
        )

    def _api(self, endpoint: str, params: dict[str, str]) -> dict[str, Any]:
        """One MediaWiki API call, returning parsed JSON."""
        query = dict(params)
        query.setdefault("format", "json")
        query.setdefault("formatversion", "1")
        url = f"{endpoint}?{urllib.parse.urlencode(query)}"
        raw = self._fetch(url, accept="application/json")
        try:
            parsed = json.loads(raw)
        except ValueError as exc:
            raise WikiTransportError(f"{_host(endpoint)} returned non-JSON") from exc
        if not isinstance(parsed, dict):
            raise WikiTransportError(f"{_host(endpoint)} returned an unexpected shape")
        if "error" in parsed:
            # A MediaWiki API-level error (bad parameter, blocked) is not a 4xx at
            # the HTTP layer, so it has to be checked for explicitly.
            detail = parsed["error"]
            code = detail.get("code") if isinstance(detail, dict) else detail
            raise WikiTransportError(f"{_host(endpoint)} API error: {code}")
        return parsed

    # -- Wikidata ----------------------------------------------------------

    def search_people(self, name: str, *, limit: int = 5, language: str = "en") -> list[Any]:
        """``wbsearchentities`` hits for ``name``, most relevant first."""
        if not name.strip():
            return []
        payload = self._api(
            WIKIDATA_API,
            {
                "action": "wbsearchentities",
                "search": name.strip(),
                "language": language,
                "uselang": language,
                "type": "item",
                "limit": str(max(1, min(int(limit), 20))),
            },
        )
        hits = payload.get("search")
        return list(hits) if isinstance(hits, list) else []

    def claims_for(self, qids: list[str]) -> dict[str, dict[str, Any]]:
        """``claims`` for up to 50 items, keyed by QID.

        One call for every candidate rather than one per candidate: 50 ids per
        request is the API's documented ceiling, and batching is what keeps a
        five-candidate disambiguation to two requests instead of six.
        """
        unique = [q for q in dict.fromkeys(qids) if q]
        if not unique:
            return {}
        payload = self._api(
            WIKIDATA_API,
            {"action": "wbgetentities", "ids": "|".join(unique[:50]), "props": "claims"},
        )
        entities = payload.get("entities")
        if not isinstance(entities, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for qid, entity in entities.items():
            if isinstance(entity, dict) and isinstance(entity.get("claims"), dict):
                out[str(qid).upper()] = entity["claims"]
        return out

    def labels_for(self, qid: str, *, language: str = "en") -> tuple[str, tuple[str, ...]]:
        """``(label, aliases)`` for one item.

        Fetched separately from the search hit because a hit's ``aliases`` is only
        the string that matched, while the identity gate wants every rendering the
        item is known by.

        ``mul`` is requested too and used when ``language`` has no label. Wikidata's
        "default for all languages" label replaced the redundant per-language ones on
        many items, so Q7186 (Marie Curie) now has NO ``en`` label at all — only
        ``mul``. Reading ``en`` alone returned an empty name for a stated id, every
        name search then ran for ``title:""``, and the run reported "no candidates"
        for one of the best-documented people there is. Found live on <prefix>-<env>.
        ``wbsearchentities`` already falls back to ``mul``, which is why a searched
        name was never affected. Aliases are the union of both.
        """
        payload = self._api(
            WIKIDATA_API,
            {
                "action": "wbgetentities",
                "ids": qid,
                "props": "labels|aliases",
                "languages": f"{language}|{_DEFAULT_LABEL_LANGUAGE}",
            },
        )
        entity = (payload.get("entities") or {}).get(qid) or {}
        labels = entity.get("labels") or {}
        label = next(
            (
                str((labels.get(code) or {}).get("value") or "")
                for code in (language, _DEFAULT_LABEL_LANGUAGE)
                if (labels.get(code) or {}).get("value")
            ),
            "",
        )
        all_aliases = entity.get("aliases") or {}
        aliases = tuple(
            dict.fromkeys(
                str(a["value"])
                for code in (language, _DEFAULT_LABEL_LANGUAGE)
                for a in (all_aliases.get(code) or [])
                if isinstance(a, dict) and a.get("value")
            )
        )
        return label, aliases

    # -- Commons -----------------------------------------------------------

    def file_info(self, filename: str, *, thumb_width: int = 800) -> FileInfo | None:
        """Licence metadata and a scaled URL for one Commons file.

        ``thumb_width`` is a REQUEST, not a guarantee: Commons serves the next
        permitted standard width up and then reports the width you asked for. The
        caller must measure the bytes.
        """
        clean = filename.strip().replace("_", " ")
        if not clean:
            return None
        return self._image_info({"titles": f"File:{clean}"}, thumb_width, fallback_name=clean)

    def file_info_by_pageid(self, pageid: str, *, thumb_width: int = 800) -> FileInfo | None:
        """:meth:`file_info` for a page id — the ``index.php?curid=N`` form.

        Openverse gives Commons landing pages in that form, and a verifier that only
        understood ``/wiki/File:`` fell back to scraping the HTML, which skips the
        ``Restrictions`` field entirely.
        """
        if not str(pageid).isdigit():
            return None
        return self._image_info({"pageids": str(pageid)}, thumb_width, fallback_name="")

    def _image_info(
        self, selector: dict[str, str], thumb_width: int, *, fallback_name: str
    ) -> FileInfo | None:
        payload = self._api(
            COMMONS_API,
            {
                "action": "query",
                **selector,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": str(max(200, min(int(thumb_width), 4096))),
            },
        )
        pages = (payload.get("query") or {}).get("pages")
        if not isinstance(pages, dict):
            return None
        for page in pages.values():
            if not isinstance(page, dict) or "missing" in page or "invalid" in page:
                continue
            infos = page.get("imageinfo")
            if not isinstance(infos, list) or not infos:
                continue
            info = infos[0]
            thumb = str(info.get("thumburl") or info.get("url") or "")
            if not thumb:
                continue
            name = str(page.get("title") or "").removeprefix("File:") or fallback_name
            return FileInfo(
                filename=name,
                thumb_url=thumb,
                description_url=str(info.get("descriptionurl") or ""),
                mime=str(info.get("mime") or ""),
                original_width=int(info.get("width") or 0),
                original_height=int(info.get("height") or 0),
                original_size=int(info.get("size") or 0),
                extmetadata=info.get("extmetadata")
                if isinstance(info.get("extmetadata"), dict)
                else {},
            )
        return None

    def fetch_image(self, url: str) -> bytes:
        """The image bytes, refusing any host outside ``_IMAGE_HOSTS``.

        The URL comes from the Commons API, not from a user — but it is still a
        remote service telling this Lambda what to fetch, so the host is verified
        rather than assumed. Without this, a compromised or spoofed API response
        turns the node into an SSRF vector against anything its role can reach.
        """
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in _IMAGE_HOSTS:
            raise WikiTransportError(
                f"refusing to fetch image from {parsed.scheme}://{parsed.hostname!r}; "
                f"only https to {', '.join(sorted(_IMAGE_HOSTS))} is permitted"
            )
        return self._fetch(url, accept="image/*")


def _read_capped(response: Any, limit: int) -> bytes:
    """Read at most ``limit`` bytes, raising if the body exceeds it."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = response.read(64 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise WikiTransportError(f"response exceeded {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _retry_after(exc: urllib.error.HTTPError) -> float | None:
    """``Retry-After`` in seconds, when the server sent a usable one."""
    headers = getattr(exc, "headers", None)
    if headers is None:
        return None
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        # Cap it: a server asking us to sleep longer than the Lambda's timeout is
        # better handled by failing the run than by being killed mid-sleep.
        return max(0.0, min(float(str(raw).strip()), 30.0))
    except ValueError:
        return None


def _host(url: str) -> str:
    return urllib.parse.urlsplit(url).hostname or url
