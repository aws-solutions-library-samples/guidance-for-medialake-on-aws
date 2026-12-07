"""NASA Image and Video Library — astronauts and space-programme figures.

Keyless. NASA-produced media is a work of the US federal government, so it arrives
as ``us-government-work`` — but NOT unconditionally: the library also holds partner
and press images, and NASA's media guidelines say those carry their own rights. Any
copyright notice, "courtesy of" someone other than NASA, or wire-service credit in
the description or credit fields is treated as a restriction and refused.

NASA's guidelines also forbid implying endorsement. That is a constraint on how the
art is USED, which no node can check; it is stated in the template.

## Two queries, portrait first — measured, not assumed

A plain name query is dominated by things NAMED after a famous person. Measured live
for *Sally Ride* (173 hits): the first page is eleven "Sally Ride Tribute" podium
photographs from 2013 and two panel discussions — every one correctly refused by
:mod:`matching`, and not one of them her. Her official portrait is not on it.

NASA titles its official portraits ``Portrait - Surname, Given`` (JSC), so
``"<name> portrait"`` is asked FIRST (3 hits for Sally Ride: her 1984 portrait, the
STS-7 crew portrait she is one of five in, and a 1978 candidate-class group), then
the plain name fills the rest of the page. The gates still decide; the query only
decides what they get to see.

"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

from matching import Subject, year_from_text
from rights import plain_text

from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["NasaProvider"]

_SEARCH = "https://images-api.nasa.gov/search"
_GUIDELINES = "https://www.nasa.gov/nasa-brand-center/images-and-media/"

#: A rights holder other than NASA named in the record.
_THIRD_PARTY = re.compile(
    r"©|\bcopyright\b|\(c\)\s*\d{4}|\bcourtesy\s+of\s+(?!nasa\b)|\bgetty\b|"
    r"\bassociated\s+press\b|\bap\s+photo\b|\breuters\b|\bafp\b|\bused\s+with\s+permission\b",
    re.IGNORECASE,
)


def _image_urls(links: Any) -> tuple[str, ...]:
    """The scaled renditions the search already returns: ``~medium`` then ``~small``.

    ``~orig`` is a multi-megabyte TIFF and ``~large`` can exceed the byte policy, so
    neither is offered; the platform would refuse them after the download.
    """
    hrefs = [
        str(link.get("href") or "")
        for link in (links or [])
        if isinstance(link, dict) and link.get("render") == "image"
    ]
    ordered = sorted(
        (h for h in hrefs if h.startswith("https://") and ("~medium" in h or "~small" in h)),
        key=lambda h: 0 if "~medium" in h else 1,
    )
    return tuple(dict.fromkeys(ordered))


class NasaProvider(Provider):
    id = "nasa"
    label = "NASA Image and Video Library"
    key_field = None

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        out: list[ImageCandidate] = []
        seen: set[str] = set()
        for query in (f"{subject.search_name} portrait", subject.search_name):
            if len(out) >= ctx.max_results:
                break
            status, data = ctx.fetcher.get_json(
                _SEARCH,
                params={"q": query, "media_type": "image", "page_size": ctx.max_results},
            )
            if status != 200 or not isinstance(data, dict):
                continue
            for item in ((data.get("collection") or {}).get("items")) or []:
                if not isinstance(item, dict):
                    continue
                candidate = self._candidate(item)
                if candidate is None or candidate.provider_asset_id in seen:
                    continue
                seen.add(candidate.provider_asset_id)
                out.append(candidate)
                if len(out) >= ctx.max_results:
                    break
        return out

    def _candidate(self, item: dict[str, Any]) -> ImageCandidate | None:
        data = (item.get("data") or [{}])[0]
        if not isinstance(data, dict) or data.get("media_type") not in (None, "image"):
            return None
        urls = _image_urls(item.get("links"))
        nasa_id = str(data.get("nasa_id") or "").strip()
        if not urls or not nasa_id:
            return None
        description = plain_text(data.get("description"), limit=600)
        photographer = plain_text(data.get("photographer"), limit=150)
        secondary = plain_text(data.get("secondary_creator"), limit=150)
        credit_fields = " ".join(x for x in (description, photographer, secondary) if x)
        third_party = _THIRD_PARTY.search(credit_fields)
        creator = photographer or secondary or "NASA"
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=nasa_id,
            title=plain_text(data.get("title"), limit=200),
            image_urls=urls,
            source_page_url=f"https://images.nasa.gov/details/{urllib.parse.quote(nasa_id)}",
            description=description,
            tags=tuple(str(k) for k in (data.get("keywords") or []) if k),
            date_year=year_from_text(data.get("date_created")),
            creator_name=creator,
            credit_line=f"NASA{' / ' + str(data.get('center')) if data.get('center') else ''}",
            license_code="us-government-work",
            license_url=_GUIDELINES,
            rights_statement="NASA media guidelines: not copyrighted unless noted",
            restrictions=f"third-party rights noted: {third_party.group(0)}" if third_party else "",
            verification=VERIFY_FIRST_PARTY,
        )
