"""Checking an aggregator's licence claim against the original page.

The report is explicit that aggregators must not be believed: Openverse "does not
verify each work's license", and for DPLA "do not assume the image inherits the API
metadata license". Its rights gate requires that "the original page is reachable"
and "the rights statement agrees with the aggregator". This module is that gate.

Two methods, strongest first:

* **commons-api** — when the original is a Wikimedia Commons file (common for
  Openverse), the file's own ``extmetadata`` is fetched and its licence compared.
  That is the rights record itself, not a page about it.
* **landing-page** — otherwise the landing page is fetched (through
  :attr:`NodeContext.external_http`, since its host is the aggregator's choice) and must
  LINK the same licence: its deed URL, or its rightsstatements.org URI. Measured
  live: a Flickr photo page does link its ``creativecommons.org/licenses/by-sa/2.0``
  deed, so this works for the dominant Openverse source.

A page that cannot be fetched is a refusal, not a pass. That includes bot
protection: loc.gov answers an HTML request from this client with **403** while
serving the same record as JSON, which is why LOC is verified first-party rather
than here. "We could not check" must never become "it checked out".

"""

from __future__ import annotations

import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from node_middleware import FetchRefusedError, TransientFetchError
from rights import evaluate_rights, licence_evidence_fragments

__all__ = [
    "REASON_LANDING_BLOCKED",
    "REASON_LANDING_UNREACHABLE",
    "REASON_RIGHTS_DISAGREE",
    "Verification",
    "now_iso",
    "verify_landing",
]

REASON_LANDING_UNREACHABLE = "landing_unreachable"
#: The holder's site answered with a bot wall (a challenge page, or 403/429) instead
#: of the record. Still a refusal — nothing was confirmed — but not a disagreement:
#: measured with the DPLA key, every NYPL landing page came back as an Incapsula
#: challenge and the Library Company of Philadelphia's as a 403, and both were being
#: reported as ``rights_disagree``, which reads as "the page contradicts the licence".
REASON_LANDING_BLOCKED = "landing_blocked"
REASON_RIGHTS_DISAGREE = "rights_disagree"

#: Markers of an anti-bot interstitial rather than a record page.
_BOT_WALL_MARKERS = (
    "_incapsula_resource",
    "/cdn-cgi/challenge-platform/",
    "cf-chl-",
    "<title>just a moment...</title>",
)
_BOT_WALL_STATUSES = frozenset({401, 403, 429})

#: Landing pages are HTML documents; anything bigger is not one worth parsing.
_MAX_LANDING_BYTES = 3 * 1024 * 1024


def now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class Verification:
    ok: bool
    method: str
    reason: str = ""
    checked_at: str = ""
    #: The check could not be made because something was DOWN, as opposed to the
    #: page refusing or disagreeing. The orchestrator treats it as inconclusive.
    transient: bool = False
    #: The rights decision made on the ORIGINAL record, when the check read one (the
    #: ``commons-api`` method). The orchestrator uses it in place of the aggregator's
    #: claim — for the credit as well as the verdict — because it is the rights
    #: record itself rather than somebody's copy of it.
    authoritative_rights: Any = None

    def as_report(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "method": self.method,
            "reason": self.reason,
            "checkedAt": self.checked_at,
        }


_COMMONS_HOSTS = frozenset({"commons.wikimedia.org", "commons.m.wikimedia.org"})


def _commons_reference(url: str) -> tuple[str, str] | None:
    """How to address a Commons landing page through the API, else ``None``.

    Returns ``("title", "Name.jpg")`` or ``("pageid", "140844521")``. Every form a
    live aggregator has handed over is covered: ``/wiki/File:Name.jpg``,
    ``/w/index.php?title=File:Name.jpg`` and — Openverse's usual form for Commons
    works — ``/w/index.php?curid=140844521``. The last one used to be unrecognised,
    so verification fell back to scraping the HTML for a deed link, which confirmed
    the licence while skipping the Commons ``Restrictions`` field altogether.
    """
    parts = urllib.parse.urlsplit(url)
    if (parts.hostname or "").casefold() not in _COMMONS_HOSTS:
        return None
    path = urllib.parse.unquote(parts.path)
    if path.startswith("/wiki/File:"):
        return ("title", path[len("/wiki/File:") :])
    query = dict(urllib.parse.parse_qsl(parts.query))
    title = query.get("title", "")
    if title.startswith("File:"):
        return ("title", title[len("File:") :])
    curid = query.get("curid", "")
    if curid.isdigit():
        return ("pageid", curid)
    return None


def _is_commons(url: str) -> bool:
    return (urllib.parse.urlsplit(url).hostname or "").casefold() in _COMMONS_HOSTS


def verify_landing(
    *,
    landing_url: str,
    license_code: str,
    fetcher: Any,
    wiki: Any = None,
) -> Verification:
    """Confirm that the original source states the licence the aggregator claimed."""
    checked_at = now_iso()
    if not landing_url:
        return Verification(False, "landing-page", REASON_LANDING_UNREACHABLE, checked_at)

    if _is_commons(landing_url):
        # A Commons original is ALWAYS judged by its rights record, never by its HTML:
        # the page links its licence deed whether or not the file carries a
        # restriction, so a page scrape would pass exactly the files Commons refuses.
        reference = _commons_reference(landing_url)
        if reference is None or wiki is None:
            return Verification(False, "commons-api", REASON_RIGHTS_DISAGREE, checked_at)
        kind, value = reference
        try:
            lookup = wiki.file_info_by_pageid if kind == "pageid" else wiki.file_info
            info = lookup(value)
        except Exception:  # noqa: BLE001 — any failure to check is a refusal
            return Verification(
                False, "commons-api", REASON_LANDING_UNREACHABLE, checked_at, transient=True
            )
        if info is None:
            return Verification(False, "commons-api", REASON_LANDING_UNREACHABLE, checked_at)
        decision = evaluate_rights(
            info.extmetadata, source_page_url=info.description_url, allowed_licenses=(license_code,)
        )
        if decision.license_code != license_code.casefold():
            return Verification(False, "commons-api", REASON_RIGHTS_DISAGREE, checked_at)
        # The licence agreeing is not enough: the Commons record's OWN gates must pass
        # too. Openverse re-serves Commons files without Commons' ``Restrictions``
        # field — measured live, *Rolf Veldkamp*'s P18 is refused on Commons as
        # ``restricted`` (a personality-rights notice) while Openverse offers the very
        # same file, licence intact and restriction gone. Comparing only the code
        # would publish through the aggregator what the source itself refused.
        if not decision.allowed:
            return Verification(False, "commons-api", decision.reason, checked_at)
        return Verification(True, "commons-api", "", checked_at, authoritative_rights=decision)

    fragments = licence_evidence_fragments(license_code)
    if not fragments:
        # Nothing a page could say that would confirm this code — so it is not
        # confirmable, and an unconfirmable aggregator claim is refused.
        return Verification(False, "landing-page", REASON_RIGHTS_DISAGREE, checked_at)
    try:
        page = fetcher.get(
            landing_url, accept="text/html,application/xhtml+xml", max_bytes=_MAX_LANDING_BYTES
        )
    except FetchRefusedError:
        return Verification(False, "landing-page", REASON_LANDING_UNREACHABLE, checked_at)
    except TransientFetchError:
        return Verification(
            False, "landing-page", REASON_LANDING_UNREACHABLE, checked_at, transient=True
        )
    if page.status in _BOT_WALL_STATUSES:
        return Verification(False, "landing-page", REASON_LANDING_BLOCKED, checked_at)
    if not page.ok:
        return Verification(False, "landing-page", REASON_LANDING_UNREACHABLE, checked_at)
    # ``\/`` → ``/``: single-page record viewers (CONTENTdm, measured) embed the
    # item's metadata as JSON in the HTML, where the rights URI's slashes are escaped.
    text = page.body.decode("utf-8", "replace").replace("\\/", "/").casefold()
    agrees = any(fragment.casefold() in text for fragment in fragments)
    if not agrees and any(marker in text for marker in _BOT_WALL_MARKERS):
        return Verification(False, "landing-page", REASON_LANDING_BLOCKED, checked_at)
    return Verification(
        agrees, "landing-page", "" if agrees else REASON_RIGHTS_DISAGREE, checked_at
    )
