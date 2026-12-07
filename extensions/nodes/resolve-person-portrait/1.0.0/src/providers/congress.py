"""Congress.gov member portraits — an exact lookup by Bioguide id, never a search.

The strongest identity path any fallback has: Wikidata's ``P1157`` names the
member's Bioguide id, and ``GET /v3/member/{id}`` returns that member. No name is
matched, so there is nothing to be confused about.

## Why it will usually refuse today — measured, not assumed

The portrait Congress.gov serves is **175×219** (House) or **180×225** (Senate).
The platform refuses presentation art under 200 px on either edge, so every current
portrait ends in ``image_too_small``. That is reported with the real dimensions, not
hidden. No larger variant is served under ``/img/member/``; the House Clerk's site
has 335×410 images, but that is a different source with its own terms and is out of
scope for this provider.

## Rights

``depiction.attribution`` is the only rights information the API gives, and it
takes two observed forms:

* ``Courtesy U.S. Senate Historical Office`` — a federal office's own photograph,
  read as ``us-government-work``;
* ``Image courtesy of the Member`` — supplied by the member's office, possibly from
  a private photographer. That grants nothing verifiable, so it is left without a
  licence code and refused as ``license_unknown``, with the text kept as evidence.

Requires an api.data.gov key (the same key the Smithsonian uses), sent in the
``X-Api-Key`` header so it never appears in a URL.

"""

from __future__ import annotations

import re
import urllib.parse

from matching import Subject
from rights import plain_text

from providers.base import VERIFY_FIRST_PARTY, ImageCandidate, Provider, ProviderContext

__all__ = ["CongressProvider"]

_API = "https://api.congress.gov/v3/member/{}"

#: Attributions naming a federal office as the photograph's source.
_GOVERNMENT_SOURCE = re.compile(
    r"senate historical office|senate photographic studio|house photography|"
    r"office of photography|collection of the u\.?s\.? house|architect of the capitol|"
    r"government publishing office|\bgpo\b|pictorial directory|library of congress",
    re.IGNORECASE,
)


class CongressProvider(Provider):
    id = "congress"
    label = "Congress.gov"
    key_field = "congressIntegration"
    key_header = "X-Api-Key"

    def applicable(self, subject: Subject, ctx: ProviderContext) -> bool:  # noqa: ARG002 — the Provider interface
        return bool(subject.bioguide_id)

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        bioguide = str(subject.bioguide_id or "").strip().upper()
        if not re.fullmatch(r"[A-Z][0-9]{6}", bioguide):
            return []
        status, data = ctx.fetcher.get_json(
            _API.format(urllib.parse.quote(bioguide)),
            params={"format": "json"},
            auth=ctx.auth,
        )
        self.check_auth(status, self.label)
        member = (data or {}).get("member") or {}
        depiction = member.get("depiction") or {}
        image_url = str(depiction.get("imageUrl") or "").strip()
        if not image_url:
            return []
        attribution = plain_text(depiction.get("attribution"), limit=300)
        governmental = bool(_GOVERNMENT_SOURCE.search(attribution))
        return [
            ImageCandidate(
                provider=self.id,
                provider_asset_id=bioguide,
                title=str(member.get("directOrderName") or subject.label),
                image_urls=(image_url,),
                source_page_url=f"https://bioguide.congress.gov/search/bio/{bioguide}",
                credit_line=attribution or None,
                license_code="us-government-work" if governmental else None,
                rights_statement=attribution or None,
                verification=VERIFY_FIRST_PARTY,
                authority_match=True,
                authority_evidence=f"US Congress Bioguide {bioguide}",
            )
        ]
