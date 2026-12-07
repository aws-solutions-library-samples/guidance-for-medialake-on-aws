"""Smithsonian Open Access — the report's "high-confidence archival source".

Two properties make it strong, both verified on live records:

* **Rights are the Smithsonian's own.** A media file whose ``usage.access`` is
  ``CC0`` is released CC0 by the institution holding it; nothing needs checking
  against another page. Anything else is skipped — the report: "select only assets
  actually carrying the CC0 designation".
* **Identity can be asserted, not inferred.** National Portrait Gallery records name
  the depicted person in a ``Sitter`` role with life dates
  (``Frederick Douglass, Feb 1818 - 20 Feb 1895``). When that agrees with Wikidata,
  it is an authority match. The ``Artist`` role never counts: a work BY the person
  is not a portrait OF them, and searching a photographer's name returns their
  landscapes.

Images come from the IDS delivery service with ``&max=1200``, which serves a scaled
JPEG with no embedded metadata (730×1200 for the Douglass portrait, measured).

Requires an api.data.gov key, sent in the ``X-Api-Key`` header.

"""

from __future__ import annotations

import re
from typing import Any

from matching import Subject, year_from_text
from rights import plain_text

from providers.authority import sitter_matches
from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["SmithsonianProvider"]

_SEARCH = "https://api.si.edu/openaccess/api/v1.0/search"
_CREATOR_ROLES = ("artist", "photographer", "maker", "creator", "engraver", "printmaker")


def _entries(block: Any) -> list[dict[str, Any]]:
    return [e for e in (block or []) if isinstance(e, dict)]


def _strip_dates(name: str) -> str:
    """``"George Kendall Warren, 1834 - 29 Nov 1884"`` → ``"George Kendall Warren"``."""
    return re.sub(r",\s*[^,]*\d{4}.*$", "", name or "").strip()


class SmithsonianProvider(Provider):
    id = "smithsonian"
    label = "Smithsonian Open Access"
    key_field = "smithsonianIntegration"
    key_header = "X-Api-Key"

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        name = subject.search_name.replace('"', "")
        status, data = ctx.fetcher.get_json(
            _SEARCH,
            params={"q": f'"{name}" AND online_media_type:"Images"', "rows": ctx.max_results},
            auth=ctx.auth,
        )
        self.check_auth(status, self.label)
        rows = ((data or {}).get("response") or {}).get("rows") or []
        candidates: list[ImageCandidate] = []
        for row in rows:
            if isinstance(row, dict):
                candidates.extend(self._candidates(row, subject))
        return candidates

    def _candidates(self, row: dict[str, Any], subject: Subject) -> list[ImageCandidate]:
        content = row.get("content") or {}
        freetext = content.get("freetext") or {}
        described = content.get("descriptiveNonRepeating") or {}
        record_usage = str(((described.get("metadata_usage") or {}).get("access")) or "")

        names = _entries(freetext.get("name"))
        sitters = [
            e.get("content") or ""
            for e in names
            if str(e.get("label") or "").casefold() == "sitter"
        ]
        authority = next((s for s in sitters if sitter_matches(subject, s)), "")
        creator = next(
            (
                _strip_dates(e.get("content") or "")
                for e in names
                if str(e.get("label") or "").casefold() in _CREATOR_ROLES
            ),
            None,
        )
        credit = next((e.get("content") for e in _entries(freetext.get("creditLine"))), None)
        date_year = year_from_text([e.get("content") for e in _entries(freetext.get("date"))])
        # plain_text: Smithsonian titles carry markup ("<I>Frederick Douglass</I>"),
        # which would otherwise reach the run's output and every title comparison.
        title = plain_text(
            row.get("title") or ((described.get("title") or {}).get("content")) or "", limit=300
        )
        source_page = str(described.get("record_link") or described.get("guid") or "")

        media = ((described.get("online_media") or {}).get("media")) or []
        out: list[ImageCandidate] = []
        for item in media:
            if not isinstance(item, dict) or item.get("type") != "Images":
                continue
            usage = str(((item.get("usage") or {}).get("access")) or "")
            delivery = str(item.get("content") or "")
            if not delivery.startswith("https://ids.si.edu/"):
                continue
            # CC0 on BOTH the record and the file, or no licence at all — the
            # rights gate then refuses it with the text as evidence.
            is_cc0 = usage.upper() == "CC0" and record_usage.upper() == "CC0"
            out.append(
                ImageCandidate(
                    provider=self.id,
                    provider_asset_id=str(item.get("idsId") or row.get("id") or ""),
                    title=title,
                    image_urls=(f"{delivery}&max=1200", f"{delivery}&max=800"),
                    source_page_url=source_page,
                    description=plain_text(item.get("altTextAccessibility"), limit=300),
                    date_year=date_year,
                    creator_name=creator,
                    credit_line=credit,
                    license_code="cc0" if is_cc0 else None,
                    license_url="https://creativecommons.org/publicdomain/zero/1.0/"
                    if is_cc0
                    else None,
                    rights_statement=f"Smithsonian usage: {usage or 'unspecified'}",
                    verification=VERIFY_FIRST_PARTY,
                    authority_match=bool(authority),
                    authority_evidence=f"Smithsonian Sitter: {authority}" if authority else "",
                )
            )
        return out
