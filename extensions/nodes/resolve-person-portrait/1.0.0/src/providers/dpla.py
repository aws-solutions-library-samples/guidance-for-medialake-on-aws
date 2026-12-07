"""Digital Public Library of America — aggregated US libraries, archives and museums.

Written against the published field reference
(``pro.dp.la/developers/field-reference``) and since run against the live API; the
fixtures keep the documented shape.

The report: rights are "provider/item-specific" and "do not assume the image
inherits the API metadata license". So:

* the item's ``rights`` field (``edm:rights`` — a rightsstatements.org or CC URI) is
  normalized to a code, and anything unrecognized is refused;
* every result is marked for **landing-page verification** against ``isShownAt``,
  exactly like Openverse: DPLA relays a statement made by someone else;
* a subject heading with matching life years is an authority match, as for LOC.

Measured live: many holders publish ``isShownAt`` and ``object`` as ``http://``. The
fetcher is https-only, so every such result used to end as ``landing_unreachable``
without a request being made. Both are upgraded — a holder that does not serve https
still fails, just honestly.

``object`` is DPLA's thumbnail, often far below the platform's 200 px minimum (a
CONTENTdm one measured 91x120). For a CONTENTdm record — the most common holder
platform behind DPLA — the holder's own IIIF endpoint is asked for a scaled rendition
first, on the landing page's host; the thumbnail stays as the fallback, and one that
is still too small ends as ``image_too_small`` with the real dimensions reported.

Requires an API key, sent as the ``api_key`` query parameter — the only form DPLA
documents. ``ctx.external_http`` adds it per request to ``api.dp.la`` only, strips it
from the URL it hands back, and names only the host in errors.

"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

from matching import Subject, year_from_text
from rights import license_code_from_url, plain_text

from providers.authority import heading_matches
from providers.base import VERIFY_LANDING, ImageCandidate, Provider, ProviderContext

__all__ = ["DplaProvider"]

_SEARCH = "https://api.dp.la/v2/items"

#: A CONTENTdm record page, old (``/cdm/ref/``) and current (``/digital/``) forms.
#: The path shape is CONTENTdm's own, so it is matched on any host — many holders
#: run CONTENTdm under their own domain.
_CONTENTDM_RECORD = re.compile(r"^/(?:cdm/ref/|digital/)collection/([A-Za-z0-9_-]+)/id/(\d+)/?$")


def _https(url: str) -> str:
    return "https://" + url[len("http://") :] if url.startswith("http://") else url


def _contentdm_rendition(landing: str, width: int) -> str:
    """The holder's IIIF rendition for a CONTENTdm record page, or ``""``."""
    parts = urllib.parse.urlsplit(landing)
    match = _CONTENTDM_RECORD.match(parts.path)
    if parts.scheme != "https" or not parts.hostname or not match:
        return ""
    collection, record = match.groups()
    return f"https://{parts.hostname}/iiif/2/{collection}:{record}/full/{width},/0/default.jpg"


def _first(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return next((_first(v) for v in value if v), "")
    if isinstance(value, dict):
        return str(value.get("name") or value.get("displayDate") or "")
    return str(value or "")


def _all(value: Any) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [_first(v) for v in value if v]
    return [_first(value)] if value else []


class DplaProvider(Provider):
    id = "dpla"
    label = "Digital Public Library of America"
    key_field = "dplaIntegration"
    key_query = "api_key"

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        name = subject.search_name.replace('"', "")
        status, data = ctx.fetcher.get_json(
            _SEARCH,
            params={
                "q": f'"{name}"',
                "sourceResource.type": "image",
                "page_size": ctx.max_results,
            },
            auth=ctx.auth,
        )
        self.check_auth(status, self.label)
        out: list[ImageCandidate] = []
        for doc in (data or {}).get("docs") or []:
            if isinstance(doc, dict):
                candidate = self._candidate(doc, subject, ctx.thumb_width)
                if candidate is not None:
                    out.append(candidate)
        return out

    def _candidate(
        self, doc: dict[str, Any], subject: Subject, width: int
    ) -> ImageCandidate | None:
        image = _https(_first(doc.get("object")))
        landing = _https(_first(doc.get("isShownAt")))
        if not image or not landing:
            return None
        rendition = _contentdm_rendition(landing, width)
        resource = doc.get("sourceResource") or {}
        rights_uri = _first(doc.get("rights"))
        headings = _all(resource.get("subject"))
        heading = next((h for h in headings if heading_matches(subject, h)), "")
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=str(doc.get("id") or ""),
            title=plain_text(_first(resource.get("title")), limit=300),
            image_urls=(rendition, image) if rendition else (image,),
            source_page_url=landing,
            description=plain_text(_first(resource.get("description")), limit=400),
            date_year=year_from_text(resource.get("date")),
            creator_name=plain_text(_first(resource.get("creator")), limit=200) or None,
            credit_line=plain_text(_first(doc.get("dataProvider")), limit=200) or None,
            license_code=license_code_from_url(rights_uri),
            license_url=rights_uri or None,
            rights_statement=plain_text(
                " ".join(_all(resource.get("rights"))) or rights_uri, limit=400
            )
            or None,
            verification=VERIFY_LANDING,
            authority_match=bool(heading),
            authority_evidence=f"DPLA subject heading: {heading}" if heading else "",
        )
