"""Europeana — European cultural-heritage collections.

The report: "``reusability=open`` restricts results to PDM, CC0, CC BY or CC BY-SA"
and "each object's ``edm:rights`` controls reuse". The ``rights`` URI is the providing
institution's own statement, so it is taken as first-party and normalized through
:func:`rights.license_code_from_url`.

The search is the noisiest of the report's sources, measured live for *Marie Curie*:
a rose cultivar named after her ("Rosa 'Marie Curie ®'", correctly CC BY-SA licensed),
corals, stamps, and a portrait of her with her daughters. :mod:`matching` refuses all
of those. The search is restricted to TITLE matches (``title:"…"``); a free-text
search returned records that merely mention her.

**Creator is often absent.** The Wellcome Collection portraits it returns are CC BY
with no ``dcCreator``, and CC BY requires the creator to be credited "if supplied".
This node does not substitute the holding institution for a missing creator — the
report treats a missing author as a review condition — so those are refused as
``credit_incomplete`` rather than credited to someone who did not make them.

Requires an API key, sent in the ``X-Api-Key`` header.

"""

from __future__ import annotations

import urllib.parse
from typing import Any

from matching import Subject, year_from_text
from rights import license_code_from_url, plain_text

from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["EuropeanaProvider"]

_SEARCH = "https://api.europeana.eu/record/v2/search.json"


def _first(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return next((str(v) for v in value if v), "")
    if isinstance(value, dict):
        # Language maps: {"def": [...], "en": [...]}
        for key in ("en", "def"):
            if value.get(key):
                return _first(value[key])
        return next((_first(v) for v in value.values() if v), "")
    return str(value or "")


def _without_tracking(url: str) -> str:
    """Europeana appends ``utm_*`` parameters to ``guid``; a stored credit should not."""
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if not k.startswith("utm_")]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


class EuropeanaProvider(Provider):
    id = "europeana"
    label = "Europeana"
    key_field = "europeanaIntegration"
    key_header = "X-Api-Key"

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        name = subject.search_name.replace('"', "")
        status, data = ctx.fetcher.get_json(
            _SEARCH,
            params={
                "query": f'title:"{name}"',
                "reusability": "open",
                "media": "true",
                "qf": "TYPE:IMAGE",
                "rows": ctx.max_results,
            },
            auth=ctx.auth,
        )
        self.check_auth(status, self.label)
        out: list[ImageCandidate] = []
        for item in (data or {}).get("items") or []:
            if isinstance(item, dict):
                candidate = self._candidate(item)
                if candidate is not None:
                    out.append(candidate)
        return out

    def _candidate(self, item: dict[str, Any]) -> ImageCandidate | None:
        original = _first(item.get("edmIsShownBy"))
        preview = _first(item.get("edmPreview"))
        urls = tuple(u for u in (original, preview) if u)
        if not urls:
            return None
        rights_uri = _first(item.get("rights"))
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=str(item.get("id") or ""),
            title=plain_text(_first(item.get("title")), limit=300),
            image_urls=urls,
            source_page_url=_without_tracking(str(item.get("guid") or "")),
            description=plain_text(_first(item.get("dcDescription")), limit=400),
            date_year=year_from_text(item.get("year")),
            creator_name=plain_text(_first(item.get("dcCreator")), limit=200) or None,
            credit_line=plain_text(_first(item.get("dataProvider")), limit=200) or None,
            license_code=license_code_from_url(rights_uri),
            license_url=rights_uri or None,
            rights_statement=rights_uri or None,
            verification=VERIFY_FIRST_PARTY,
        )
