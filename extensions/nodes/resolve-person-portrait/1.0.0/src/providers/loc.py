"""Library of Congress Prints & Photographs — keyless, first-party, rights-filtered.

The report: "Useful, but rights filtering is mandatory". Measured on a live search
for *Frederick Douglass*, the same result page carried real portraits alongside
restricted prints, a quotation poster, an event photograph and eight photographs of
*Frederick Douglass Blvd.* in Harlem. So:

* **Rights**: accepted only when ``rights_advisory`` BEGINS "No known restrictions on
  publication" AND the record is not ``access_restricted``. Everything else —
  "Publication may be restricted", "Rights status not evaluated" — is left without a
  licence code and refused with the advisory kept as evidence. LOC's statement is a
  determination, not a licence; it maps to ``no-known-copyright``.
* **Identity**: a subject heading naming the person with matching life years is an
  authority match (see :mod:`providers.authority`), which also rejects the
  ``--Quotations`` and ``--Homes & haunts`` subdivisions. Records without one still
  go through the ordinary text gates, which is what stops the street photographs.

The JSON API is used rather than the HTML page: loc.gov answers this client's HTML
requests with 403 while serving the same record as JSON, so the record IS the
first-party rights evidence and no landing-page check is attempted.

"""

from __future__ import annotations

import re
from typing import Any

from matching import Subject, year_from_text
from rights import plain_text

from providers.authority import heading_matches
from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["LibraryOfCongressProvider"]

_SEARCH = "https://www.loc.gov/photos/"
_NO_KNOWN_RESTRICTIONS = "no known restrictions on publication"
_SIZE_FRAGMENT = re.compile(r"#h=(\d+)&w=(\d+)")
_CREDIT = "Library of Congress, Prints & Photographs Division"


def _as_text(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value if v)
    return str(value or "")


def _image_urls(urls: Any) -> tuple[str, ...]:
    """Every JPEG the record offers, LARGEST first, fragments removed.

    LOC encodes each size in the URL fragment (``…v.jpg#h=1024&w=843``). Largest
    first because the byte policy then decides, and a 150 px thumbnail is below the
    platform minimum anyway.
    """
    sized: list[tuple[int, str]] = []
    for url in urls or []:
        text = str(url or "")
        bare = text.split("#", 1)[0]
        if not bare.startswith("https://") or not bare.lower().endswith((".jpg", ".jpeg", ".png")):
            continue
        match = _SIZE_FRAGMENT.search(text)
        width = int(match.group(2)) if match else 0
        sized.append((width, bare))
    sized.sort(key=lambda pair: pair[0], reverse=True)
    return tuple(dict.fromkeys(url for _, url in sized))


class LibraryOfCongressProvider(Provider):
    id = "loc"
    label = "Library of Congress"
    key_field = None

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        status, data = ctx.fetcher.get_json(
            _SEARCH,
            params={
                "q": subject.search_name,
                "fo": "json",
                "c": ctx.max_results,
                "fa": "online-format:image",
            },
        )
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[ImageCandidate] = []
        for result in data.get("results") or []:
            if isinstance(result, dict):
                candidate = self._candidate(result, subject)
                if candidate is not None:
                    out.append(candidate)
        return out

    def _candidate(self, result: dict[str, Any], subject: Subject) -> ImageCandidate | None:
        urls = _image_urls(result.get("image_url"))
        if not urls:
            return None
        item = result.get("item") or {}
        advisory = plain_text(_as_text(item.get("rights_advisory")), limit=400)
        restricted = bool(result.get("access_restricted"))
        permitted = (not restricted) and advisory.casefold().startswith(_NO_KNOWN_RESTRICTIONS)
        subjects = [str(s) for s in (item.get("subjects") or []) if s]
        heading = next((h for h in subjects if heading_matches(subject, h)), "")
        contributors = [str(c).strip(" ,") for c in (item.get("contributor_names") or []) if c]
        reproduction = str(item.get("reproduction_number") or "").strip()
        source_page = str(result.get("url") or "").replace("http://", "https://", 1)
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=str(result.get("id") or source_page),
            title=str(result.get("title") or ""),
            image_urls=urls,
            source_page_url=source_page,
            description=plain_text(_as_text(item.get("summary")), limit=300),
            date_year=year_from_text(result.get("date")),
            creator_name=contributors[0] if contributors else None,
            credit_line=f"{_CREDIT}{', ' + reproduction if reproduction else ''}",
            license_code="no-known-copyright" if permitted else None,
            rights_statement=advisory or ("access restricted" if restricted else None),
            restrictions="access restricted" if restricted else "",
            verification=VERIFY_FIRST_PARTY,
            authority_match=bool(heading),
            authority_evidence=f"LC subject heading: {heading}" if heading else "",
        )
