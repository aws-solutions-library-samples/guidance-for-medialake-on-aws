"""Identity helpers for runtime models.

* ``sourceKey`` — revision-, profile-, driver- and location-free install uniqueness:
  ``package:<modelId>#<variant>`` or ``hf:<repo>#<variant>``.
* ``providerModelId`` — the stable ID tenant policy, aliases and ``model_requirements``
  target: ``huggingface/<repo>#<variant>`` for Hub imports; the package ``model_id``
  (``<model_id>#<variant>`` for a non-default variant) for built-in packages.
* ``installationId``, ``deploymentId``, ``previewId``, ``rolloutId``, ``planId`` — ULIDs.
* Uniqueness hashes for the ``SOURCE#`` and ``DEPLOYKEY#`` partition keys.

Physical names are built by :func:`..drivers.base.endpoint_base_name`; this module never
parses a name back into an ID. Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime

from shared_utilities.ulid import is_valid_ulid, new_ulid, ulid_timestamp_ms

from ..errors import ErrorCode, StateError
from .enums import SourceKind

__all__ = [
    "DEFAULT_VARIANT",
    "deploy_key_hash",
    "is_ulid",
    "new_id",
    "package_source_key",
    "hf_source_key",
    "parse_source_key",
    "provider_model_id",
    "source_key_hash",
    "ulid_created_at",
]

DEFAULT_VARIANT = "default"

#: Variants come from a closed, source-declared set (``default``, ``fp16``, a reviewed
#: quantization name); callers cannot invent values, but the shape is checked here.
_VARIANT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_MODEL_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
#: ``org/name`` on the Hub; the revision (``@…``) never appears in a sourceKey.
_HF_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


def _bad(message: str) -> StateError:
    return StateError(ErrorCode.SOURCE_KEY_INVALID, message)


def _check_variant(variant: str) -> None:
    if not _VARIANT.match(variant):
        raise _bad(f"variant {variant!r} is not a declared variant name")


def package_source_key(model_id: str, variant: str = DEFAULT_VARIANT) -> str:
    """``package:<modelId>#<variant>`` — never a package version, profile or location."""
    if not _MODEL_ID.match(model_id):
        raise _bad(f"package model_id {model_id!r} is not a valid model id")
    _check_variant(variant)
    return f"package:{model_id}#{variant}"


def hf_source_key(repo: str, variant: str = DEFAULT_VARIANT) -> str:
    """``hf:<repo>#<variant>`` — the commit belongs to a Version, never to the key."""
    if not _HF_REPO.match(repo):
        raise _bad(f"Hub repository {repo!r} must be <org>/<name> without a revision")
    _check_variant(variant)
    return f"hf:{repo}#{variant}"


def parse_source_key(source_key: str) -> tuple[SourceKind, str, str]:
    """Split a sourceKey into ``(kind, model_id_or_repo, variant)``, validating its shape."""
    kind, sep, rest = source_key.partition(":")
    ident, hsep, variant = rest.rpartition("#")
    if not sep or not hsep:
        raise _bad(f"sourceKey {source_key!r} is not <kind>:<id>#<variant>")
    if kind == SourceKind.PACKAGE:
        package_source_key(ident, variant)
        return SourceKind.PACKAGE, ident, variant
    if kind == SourceKind.HF:
        hf_source_key(ident, variant)
        return SourceKind.HF, ident, variant
    raise _bad(f"sourceKey kind {kind!r} is not package or hf")


def provider_model_id(source_key: str) -> str:
    """The stable provider ID for a sourceKey."""
    kind, ident, variant = parse_source_key(source_key)
    if kind == SourceKind.HF:
        return f"huggingface/{ident}#{variant}"
    return ident if variant == DEFAULT_VARIANT else f"{ident}#{variant}"


def _sha256_json(parts: list[str]) -> str:
    # A JSON array is an unambiguous encoding (no delimiter collisions), as in base.py.
    material = json.dumps(parts, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def source_key_hash(source_key: str) -> str:
    """``sha256(sourceKey)`` for ``PK = SOURCE#<hash>``."""
    return hashlib.sha256(source_key.encode("utf-8")).hexdigest()


def deploy_key_hash(installation_id: str, location_id: str, profile: str, driver_id: str) -> str:
    """``sha256(installationId, locationId, profile, driverId)`` for ``PK = DEPLOYKEY#<hash>``."""
    return _sha256_json([installation_id, location_id, profile, driver_id])


def new_id(*, at: datetime | None = None) -> str:
    """A new URL-safe ULID (installation, deployment, preview, rollout or plan ID)."""
    return new_ulid(timestamp_ms=int(at.timestamp() * 1000) if at else None)


def is_ulid(value: str) -> bool:
    return is_valid_ulid(value)


def ulid_created_at(value: str) -> datetime:
    """The creation instant a ULID encodes; :class:`ValueError` when it is not a ULID."""
    return datetime.fromtimestamp(ulid_timestamp_ms(value) / 1000, tz=UTC)
