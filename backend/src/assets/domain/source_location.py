"""Locations that name a SOURCE in a connector's store rather than bytes in a bucket.

A live-source asset (a source watched by a connector with the ``sources`` capability)
has no object: its one Location names the source, and its media is read through the
owning connector's generic read route
(``POST /connectors/{id}/sources/{sourceRef}/read``). Everything here is the asset side
of the source asset location contract
(``contracts/source-asset-location/source-asset-location.schema.json``), which is the
same for every connector type:

* ``provider`` is ``source`` — the KIND of location, never a connector type;
* ``uri`` is the durable identity, ``source://{store}/{sourceRef}`` — registering the
  same source again resolves to the same asset. ``store`` is a connector-chosen token
  naming the store the source lives in (so identical refs in two stores never collide,
  and a connector re-created for the same store adopts its predecessor's assets);
* ``locator`` carries ``sourceRef`` (the platform routes on it) plus whatever opaque
  resolution hints the connector needs to read the source; the platform validates
  none of them and never interprets them;
* the locator never carries a credential, token or storage URL — a key naming one is
  refused, whatever else a writer sends.

A source rendition's component has a second, longer form,
``source://{store}/{sourceRef}/renditions/{rTok}[/{cTok}]`` (:func:`rendition_uri`). It is
never an identity: registration accepts only the source form (``normalize_source_locator``
is strict by default), no ``LOCPTR`` is written for it, and only the renditions route and
reads pass ``allow_rendition=True``. Its tokens are the tokens of ``locator.externalId``
and ``locator.componentExternalId`` (``domain/source_renditions.rendition_token``).

``store`` and ``sourceRef`` obey the connectors domain's ``sourceRef`` rule (URL-safe
RFC 3986 unreserved characters, lower-case, at most 128 characters), so the read route
and the identity URI name a source identically.

Code that must not treat such a Location as an S3 object (presigning, ``s3://``
parsing, pipeline triggers that read bytes) asks :func:`is_source_location`.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re

from domain.lifecycle import LifecycleState, state_of
from domain.source_renditions import rendition_token

#: The ``provider`` of a Location that names a source rather than bytes.
SOURCE_PROVIDER = "source"
SOURCE_URI_PREFIX = "source://"
#: The path segment that marks a rendition location.
RENDITIONS_SEGMENT = "renditions"
#: A provider's own id in a rendition locator: 1-256 printable characters.
_EXTERNAL_ID = re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")
#: The connectors domain's ``sourceRef`` rule (``connectors/domain/sources.py``).
MAX_TOKEN_LENGTH = 128
_TOKEN = re.compile(r"^[a-z0-9._~-]+$")
#: A locator key naming any of these is a credential and is never stored.
_SECRET_KEY_FRAGMENTS = ("secret", "token", "password", "credential")


#: Lifecycle states in which nothing may write an asset's source facts.
_GONE_STATES = frozenset({LifecycleState.TRASHED, LifecycleState.PURGING})


def in_trash(core: dict | None) -> bool:
    """True for a missing asset, or one that is trashed or being purged."""
    return core is None or state_of(core) in _GONE_STATES


class SourceLocationInvalid(ValueError):
    """A source Location that does not satisfy the contract."""


def is_source_provider(provider: str | None) -> bool:
    return provider == SOURCE_PROVIDER


def is_source_location(location: dict | None) -> bool:
    """Whether a Location row (or request) names a source rather than an object."""
    return bool(location) and is_source_provider(location.get("provider"))


def source_uri(store: str, source_ref: str) -> str:
    return f"{SOURCE_URI_PREFIX}{store}/{source_ref}"


def _token(value: object, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_TOKEN_LENGTH
        or not _TOKEN.match(value)
    ):
        raise SourceLocationInvalid(
            f"{name} must be 1-{MAX_TOKEN_LENGTH} lower-case URL-safe characters "
            "(letters, digits and - . _ ~)"
        )
    return value


def parse_source_uri(uri: str) -> tuple[str, str]:
    """``(store, sourceRef)`` of a ``source://{store}/{sourceRef}`` uri, else invalid."""
    if not isinstance(uri, str) or not uri.startswith(SOURCE_URI_PREFIX):
        raise SourceLocationInvalid("uri must be source://{store}/{sourceRef}")
    store, sep, source_ref = uri[len(SOURCE_URI_PREFIX) :].partition("/")
    if not sep:
        raise SourceLocationInvalid("uri must be source://{store}/{sourceRef}")
    return _token(store, "uri store"), _token(source_ref, "uri sourceRef")


def rendition_uri(
    store: str, source_ref: str, rendition_id: str, component_id: str | None = None
) -> str:
    """A rendition component's location: ``…/renditions/{rTok}`` or ``…/renditions/{rTok}/{cTok}``.

    The one-token form is used when the component's external id is the rendition's
    (muxed, orphan); pass ``component_id`` only when it differs (split, an audio playlist).
    """
    base = f"{source_uri(_token(store, 'store'), _token(source_ref, 'sourceRef'))}/{RENDITIONS_SEGMENT}"
    uri = f"{base}/{rendition_token(rendition_id)}"
    if component_id is not None and component_id != rendition_id:
        uri = f"{uri}/{rendition_token(component_id)}"
    return uri


def parse_source_rendition_uri(uri: str) -> tuple[str, str, str, str | None]:
    """``(store, sourceRef, rTok, cTok)`` of a rendition location uri, else invalid."""
    message = "uri must be source://{store}/{sourceRef}/renditions/{rTok}[/{cTok}]"
    if not isinstance(uri, str) or not uri.startswith(SOURCE_URI_PREFIX):
        raise SourceLocationInvalid(message)
    parts = uri[len(SOURCE_URI_PREFIX) :].split("/")
    if len(parts) not in (4, 5) or parts[2] != RENDITIONS_SEGMENT:
        raise SourceLocationInvalid(message)
    store = _token(parts[0], "uri store")
    source_ref = _token(parts[1], "uri sourceRef")
    r_tok = _token(parts[3], "uri rendition token")
    c_tok = _token(parts[4], "uri component token") if len(parts) == 5 else None
    return store, source_ref, r_tok, c_tok


def is_rendition_uri(uri: str | None) -> bool:
    try:
        parse_source_rendition_uri(str(uri or ""))
    except SourceLocationInvalid:
        return False
    return True


def parse_any_source_uri(uri: str) -> tuple[str, str]:
    """``(store, sourceRef)`` of either form; raises :class:`SourceLocationInvalid`."""
    try:
        return parse_source_uri(uri)
    except SourceLocationInvalid:
        store, source_ref, _, _ = parse_source_rendition_uri(uri)
        return store, source_ref


def _check_rendition_locator(uri: str, value: dict) -> str:
    _, source_ref, r_tok, c_tok = parse_source_rendition_uri(uri)
    external_id = value.get("externalId")
    if not isinstance(external_id, str) or not _EXTERNAL_ID.match(external_id):
        raise SourceLocationInvalid("locator.externalId is required on a rendition location")
    if rendition_token(external_id) != r_tok:
        raise SourceLocationInvalid("the uri's rendition token must be locator.externalId's token")
    if c_tok is not None:
        component_id = value.get("componentExternalId")
        if not isinstance(component_id, str) or not _EXTERNAL_ID.match(component_id):
            raise SourceLocationInvalid(
                "locator.componentExternalId is required on a two-token rendition location"
            )
        if rendition_token(component_id) != c_tok:
            raise SourceLocationInvalid(
                "the uri's component token must be locator.componentExternalId's token"
            )
    return source_ref


def normalize_source_locator(
    provider: str, uri: str, locator: dict | None, *, allow_rendition: bool = False
) -> dict:
    """The locator to STORE for a source Location; raises :class:`SourceLocationInvalid`.

    The locator is kept as the connector sent it (its hints are opaque), after checking
    that it names the uri's source and carries nothing that is a credential or a
    storage URL. Registration calls it strict, so only the source form is accepted;
    ``allow_rendition`` also accepts a rendition location whose tokens match its locator.
    """
    if not is_source_provider(provider):
        raise SourceLocationInvalid(f"provider {provider!r} is not a source provider")
    value = locator if isinstance(locator, dict) else {}
    if allow_rendition and is_rendition_uri(uri):
        source_ref = _check_rendition_locator(uri, value)
    else:
        _, source_ref = parse_source_uri(uri)
    if value.get("sourceRef") != source_ref:
        raise SourceLocationInvalid("locator.sourceRef must name the uri's source")
    for key, hint in value.items():
        if not isinstance(key, str) or any(f in key.lower() for f in _SECRET_KEY_FRAGMENTS):
            raise SourceLocationInvalid("locator must not carry a credential")
        if isinstance(hint, str) and hint.lower().startswith("s3://"):
            raise SourceLocationInvalid("locator must not carry a storage URL")
    return dict(value)


def safe_locator(provider: str | None, uri: str | None, locator: dict | None) -> dict | None:
    """The locator a READ may show: the stored locator when consistent, else ``None``.

    Non-source locators are never shown (an S3 locator is internal bookkeeping).
    """
    if not is_source_provider(provider):
        return None
    try:
        return normalize_source_locator(
            str(provider), str(uri or ""), locator, allow_rendition=True
        )
    except SourceLocationInvalid:
        return None


def source_ref_of(provider: str | None, uri: str | None, locator: dict | None) -> str | None:
    """The connector-opaque ``sourceRef`` of a source Location."""
    safe = safe_locator(provider, uri, locator)
    return None if safe is None else str(safe["sourceRef"])


#: :func:`source_registration` outcomes.
SOURCE_HELD = "held"  # this connector already holds the source's asset
SOURCE_ADOPT = "adopt"  # its connector was deleted: this connector takes the asset over
SOURCE_TAKEN = "taken"  # a live connector holds it
SOURCE_TRASHED = "trashed"  # its asset is in the trash


def source_registration(core: dict | None, *, holder: str | None, caller: str | None) -> str:
    """What registering an already-registered source means for ``caller``.

    ``holder`` is the connector the source's Location names; ``core`` is the asset's
    core row. A connector that was deleted no longer watches anything, so another
    connector of the same store may adopt its sources' assets: the delete records
    ``connector_deleted_id`` (or clears ``connector_id`` when it orphans). A live holder
    keeps its source — one asset never belongs to two connectors. An asset in the trash
    is never answered as registered: nothing could write it.
    """
    if in_trash(core):
        return SOURCE_TRASHED
    if not holder or holder == caller:
        return SOURCE_HELD
    if not core.get("connector_id") or core.get("connector_deleted_id") == holder:
        return SOURCE_ADOPT
    return SOURCE_TAKEN
