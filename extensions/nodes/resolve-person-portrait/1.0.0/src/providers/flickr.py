"""Flickr — event photography, public speakers, niche personalities.

**NOT verified against the live API.** Flickr issues keys only to account holders,
so this provider was written against the published API reference and is tested
against fixtures in that documented shape.

**Terms, not just rights.** The Flickr API "is available for non-commercial use";
commercial use requires an agreement with Flickr. That is a condition on the
DEPLOYMENT, separate from each photo's licence, and no node can check it. It is
listed last in the provider order and stated in the template for that reason.

Rights come from Flickr's own licence field, so they are first-party. The licence
ids are resolved from ``flickr.photos.licenses.getInfo`` on every run rather than
hard-coded, as the report requires: Flickr has renumbered and added licences before.
Licences map by their URL where one exists, and by name for the two that are not CC:
"No known copyright restrictions" (Flickr Commons institutions) and "United States
Government Work".

The report also notes that "Flickr users can change a photo's selected license".
The licence in force at the time of the check is recorded with ``rightsCheckedAt``;
rechecking retained records later is the scheduled-revalidation step, which is not
built.

Flickr returns HTTP 200 with ``{"stat": "fail"}`` for errors, so the status line
alone says nothing; code 100 is an invalid key.

Requires an API key, sent as the ``api_key`` query parameter — the only form the
REST API accepts.

"""

from __future__ import annotations

from typing import Any

from matching import Subject, year_from_text
from node_middleware import TransientFetchError
from rights import license_code_from_url, plain_text

from providers.base import (
    VERIFY_FIRST_PARTY,
    ImageCandidate,
    Provider,
    ProviderAuthError,
    ProviderContext,
)

__all__ = ["FlickrProvider", "license_codes_by_id"]

_REST = "https://www.flickr.com/services/rest/"
_INVALID_KEY = {100}
_UNAVAILABLE = {105, 106}

_NAMED_LICENCES = {
    "no known copyright restrictions": "no-known-copyright",
    "united states government work": "us-government-work",
}


def license_codes_by_id(payload: Any) -> dict[str, str]:
    """``{flickr licence id: this node's code}`` from ``licenses.getInfo``."""
    out: dict[str, str] = {}
    licences = ((payload or {}).get("licenses") or {}).get("license") or []
    for licence in licences:
        if not isinstance(licence, dict):
            continue
        code = license_code_from_url(licence.get("url")) or _NAMED_LICENCES.get(
            str(licence.get("name") or "").strip().casefold()
        )
        if code:
            out[str(licence.get("id"))] = code
    return out


class FlickrProvider(Provider):
    id = "flickr"
    label = "Flickr"
    key_field = "flickrIntegration"
    key_query = "api_key"

    def _call(self, ctx: ProviderContext, method: str, **params: Any) -> dict[str, Any]:
        status, data = ctx.fetcher.get_json(
            _REST,
            params={
                "method": method,
                "format": "json",
                "nojsoncallback": "1",
                **params,
            },
            auth=ctx.auth,
        )
        self.check_auth(status, self.label)
        if not isinstance(data, dict):
            raise TransientFetchError(f"{self.label} returned no data (HTTP {status})")
        if data.get("stat") != "ok":
            code = int(data.get("code") or 0)
            if code in _INVALID_KEY:
                raise ProviderAuthError(f"{self.label} refused the API key (code {code})")
            if code in _UNAVAILABLE:
                raise TransientFetchError(f"{self.label} is unavailable (code {code})")
            return {}
        return data

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        codes = license_codes_by_id(self._call(ctx, "flickr.photos.licenses.getInfo"))
        allowed = {c.casefold() for c in ctx.allowed_licenses}
        ids = sorted(
            (i for i, c in codes.items() if c in allowed),
            key=lambda i: int(i) if i.isdigit() else 0,
        )
        if not ids:
            return []
        name = subject.search_name.replace('"', "")
        data = self._call(
            ctx,
            "flickr.photos.search",
            text=f'"{name}"',
            license=",".join(ids),
            content_type="1",
            media="photos",
            safe_search="1",
            sort="relevance",
            per_page=str(ctx.max_results),
            extras="license,owner_name,date_taken,tags,description,url_b,url_c,url_z",
        )
        out: list[ImageCandidate] = []
        for photo in ((data.get("photos") or {}).get("photo")) or []:
            if isinstance(photo, dict):
                candidate = self._candidate(photo, codes)
                if candidate is not None:
                    out.append(candidate)
        return out

    def _candidate(self, photo: dict[str, Any], codes: dict[str, str]) -> ImageCandidate | None:
        photo_id = str(photo.get("id") or "")
        owner = str(photo.get("owner") or "")
        urls = tuple(str(photo[k]) for k in ("url_b", "url_c", "url_z") if photo.get(k))
        if not photo_id or not owner or not urls:
            return None
        description = photo.get("description")
        if isinstance(description, dict):
            description = description.get("_content")
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=photo_id,
            title=plain_text(photo.get("title"), limit=300),
            image_urls=urls,
            source_page_url=f"https://www.flickr.com/photos/{owner}/{photo_id}",
            description=plain_text(description, limit=400),
            tags=tuple(str(photo.get("tags") or "").split()),
            date_year=year_from_text(photo.get("datetaken")),
            creator_name=plain_text(photo.get("ownername"), limit=200) or None,
            creator_url=f"https://www.flickr.com/people/{owner}/",
            credit_line="Flickr",
            license_code=codes.get(str(photo.get("license"))),
            rights_statement=f"Flickr licence id {photo.get('license')}",
            verification=VERIFY_FIRST_PARTY,
        )
