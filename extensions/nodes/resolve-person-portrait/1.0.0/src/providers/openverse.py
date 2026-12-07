"""Openverse — the report's "best broad fallback", and an unverified aggregator.

About 800 million openly licensed works from many sources. The report's warning is
the whole design here: Openverse "explicitly says it does not verify each work's
license", so every result is marked for landing-page verification and is used only
if the ORIGINAL page (``foreign_landing_url``) is reachable and links the same
licence (see :mod:`verify`). Measured live: the dominant source is Flickr, and a
Flickr photo page does link its CC deed.

Keyless. Anonymous access is rate-limited, which one search per run stays well
inside; a 429 is retried and then reported as the source being unavailable.

The search is filtered to the licences the node's allowlist admits, so a run never
downloads metadata for a work it could not use.

Images: the original ``url`` first (for Flickr that is the 1024 px rendition), then
Openverse's own 600 px thumbnail. The thumbnail endpoint returns **406** to
``Accept: image/*`` and must be asked with a wildcard — measured, not documented.

"""

from __future__ import annotations

from typing import Any

from matching import Subject
from rights import license_code_from_openverse, plain_text

from providers.base import VERIFY_LANDING, ImageCandidate, Provider, ProviderContext

__all__ = ["OpenverseProvider", "openverse_license_filter"]

_SEARCH = "https://api.openverse.org/v1/images/"


def openverse_license_filter(allowed: tuple[str, ...]) -> str:
    """This node's licence codes as Openverse's ``license`` parameter.

    ``cc-by-sa-2.0`` → ``by-sa``. Only CC codes have an Openverse spelling; the
    determinations (``no-known-copyright`` and the rest) do not exist there.
    """
    names: list[str] = []
    for code in allowed:
        code = code.casefold()
        if code in ("cc0", "pdm"):
            names.append(code)
        elif code.startswith("cc-"):
            family = code[3:].rpartition("-")[0]
            if family:
                names.append(family)
    return ",".join(dict.fromkeys(names))


class OpenverseProvider(Provider):
    id = "openverse"
    label = "Openverse"
    key_field = None

    def search(self, subject: Subject, ctx: ProviderContext) -> list[ImageCandidate]:
        licenses = openverse_license_filter(ctx.allowed_licenses)
        if not licenses:
            return []
        status, data = ctx.fetcher.get_json(
            _SEARCH,
            params={
                "q": subject.search_name,
                "license": licenses,
                "page_size": ctx.max_results,
                "mature": "false",
            },
        )
        if status != 200 or not isinstance(data, dict):
            return []
        out: list[ImageCandidate] = []
        for result in data.get("results") or []:
            if isinstance(result, dict):
                candidate = self._candidate(result)
                if candidate is not None:
                    out.append(candidate)
        return out

    def _candidate(self, result: dict[str, Any]) -> ImageCandidate | None:
        if result.get("mature"):
            return None
        original = str(result.get("url") or "")
        thumb = str(result.get("thumbnail") or "")
        urls = tuple(u for u in (original, thumb) if u)
        landing = str(result.get("foreign_landing_url") or "")
        if not urls or not landing:
            return None
        source = str(result.get("source") or result.get("provider") or "").strip()
        return ImageCandidate(
            provider=self.id,
            provider_asset_id=str(result.get("id") or ""),
            title=plain_text(result.get("title"), limit=300),
            image_urls=urls,
            source_page_url=landing,
            tags=tuple(
                str(t.get("name"))
                for t in (result.get("tags") or [])
                if isinstance(t, dict) and t.get("name")
            ),
            creator_name=plain_text(result.get("creator"), limit=200) or None,
            creator_url=str(result.get("creator_url") or "") or None,
            credit_line=f"{source.title()} via Openverse" if source else "Openverse",
            license_code=license_code_from_openverse(
                result.get("license"), result.get("license_version")
            ),
            license_url=str(result.get("license_url") or "") or None,
            rights_statement=plain_text(result.get("attribution"), limit=400) or None,
            verification=VERIFY_LANDING,
        )

    def fetch_image(self, url: str, ctx: ProviderContext, max_bytes: int) -> bytes:
        # The thumbnail endpoint 406s on `Accept: image/*` — a wildcard is required.
        result = ctx.fetcher.get(url, accept="*/*", max_bytes=max_bytes)
        return result.body if result.ok else b""
