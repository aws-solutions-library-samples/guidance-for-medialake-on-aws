"""S3 sidecar resolver for multi-file 3D sources (OBJ + MTL, glTF + bin/images).

Some 3D formats are not self-contained: an ``.obj`` keeps its colors in a
sibling ``.mtl`` (which in turn references texture images), and a plain
``.gltf`` keeps buffers and images in sibling files. trimesh asks for those by
name through a *resolver*; with no resolver the loader silently drops materials
(``mtllib`` unresolvable → untextured, uncolored mesh) or fails outright on
external glTF buffers.

:class:`S3SiblingResolver` answers those lookups from the source object's own
S3 prefix. It is deliberately conservative:

* names are confined to the source prefix — a sidecar name comes from *file
  content*, so ``../../other-tenant/...`` must never resolve (tenant isolation),
* absolute paths, URLs and Windows drive paths are refused,
* a bounded number of siblings, each below a size cap AND below an aggregate
  byte budget, may be fetched,
* every miss raises :class:`FileNotFoundError` (an ``OSError``), which is what
  trimesh's loaders already treat as "no sidecar" — so an unresolvable or
  hostile reference degrades to the previous colorless behavior instead of
  failing the pipeline step.

Duck-typed on purpose: trimesh accepts any ``Resolver``-or-``Mapping``-like
object, so nothing here imports trimesh.
"""

from __future__ import annotations

import logging
import posixpath
import re
from typing import Any

__all__ = [
    "S3SiblingResolver",
    "MAX_SIBLING_BYTES",
    "MAX_SIBLING_FETCHES",
    "MAX_TOTAL_SIBLING_BYTES",
    "normalize_sibling_name",
    "resolve_sibling_key",
]

logger = logging.getLogger(__name__)

#: Maximum number of distinct sidecar objects fetched for one source model.
#:
#: Sized for glTF, not for OBJ. An OBJ needs a handful (one .mtl + its textures),
#: but glTF exporters emit ONE BUFFER PER MESH/PRIMITIVE — a real corpus model
#: (lighthouse-coast) references 126 ``gltf_buffer_N.bin`` files, so the previous
#: cap of 64 silently truncated it and the conversion failed with a missing
#: sidecar. The count is a blunt guard anyway; :data:`MAX_TOTAL_SIBLING_BYTES` is
#: what actually bounds the work.
MAX_SIBLING_FETCHES = 512

#: Maximum size of a single sidecar object (textures are the large ones).
MAX_SIBLING_BYTES = 64 * 1024 * 1024

#: Maximum AGGREGATE bytes fetched for one source model.
#:
#: The per-object cap alone bounded nothing useful: at the old limits a model
#: could pull 64 x 64 MiB = 4 GiB into a Lambda before anything complained. This
#: is the budget that keeps a hostile or pathological model from exhausting
#: memory, and it is what makes raising the fetch COUNT safe.
#:
#: Checked BEFORE each fetch, so the total can overshoot by at most one object
#: (i.e. ``MAX_SIBLING_BYTES``) — the same shape as the count check.
MAX_TOTAL_SIBLING_BYTES = 512 * 1024 * 1024

_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:")


def normalize_sibling_name(name: Any) -> str | None:
    """Normalize a sidecar reference to a relative POSIX path, or None.

    Returns None for anything that must not be fetched: empty names, URLs,
    absolute paths and Windows drive paths.
    """
    if not isinstance(name, str):
        return None
    cleaned = name.strip().strip('"').strip("'").replace("\\", "/").strip()
    if not cleaned or cleaned.startswith("/") or "://" in cleaned:
        return None
    if _WINDOWS_DRIVE.match(cleaned):
        return None
    return cleaned


def resolve_sibling_key(base_prefix: str, name: Any) -> str | None:
    """Resolve *name* against *base_prefix*, or None if it escapes the prefix.

    ``base_prefix`` is the source object's "directory" (its key up to the last
    ``/``, empty for a top-level key). Traversal that would leave the prefix is
    refused because sidecar names come from untrusted file content.
    """
    cleaned = normalize_sibling_name(name)
    if cleaned is None:
        return None
    prefix = base_prefix.rstrip("/")
    candidate = posixpath.normpath(posixpath.join(prefix, cleaned) if prefix else cleaned)
    if candidate in (".", "..") or candidate.startswith("../"):
        return None
    if prefix and not candidate.startswith(f"{prefix}/"):
        return None
    return candidate


class S3SiblingResolver:
    """Fetch sidecar assets from the source model's S3 prefix.

    Args:
        client: A boto3 S3 client (``ctx.s3.client``) used for reads only.
        bucket: Bucket holding the source model.
        key: Key of the source model; its prefix bounds every lookup.
        max_fetches: Cap on distinct objects fetched.
        max_bytes: Cap on the size of a single object.
        max_total_bytes: Cap on the aggregate bytes fetched for this model.
        log: Optional logger.
    """

    def __init__(
        self,
        client: Any,
        bucket: str,
        key: str,
        *,
        max_fetches: int = MAX_SIBLING_FETCHES,
        max_bytes: int = MAX_SIBLING_BYTES,
        max_total_bytes: int = MAX_TOTAL_SIBLING_BYTES,
        log: logging.Logger | None = None,
    ) -> None:
        self._client = client
        self._bucket = bucket
        self._key = key
        self._prefix = key.rsplit("/", 1)[0] if "/" in key else ""
        self._max_fetches = max_fetches
        self._max_bytes = max_bytes
        self._max_total_bytes = max_total_bytes
        self._log = log or logger
        # Keyed by (prefix, name): namespaced() clones SHARE this dict so the
        # fetch budget is shared, and two prefixes can legitimately hold the same
        # sidecar name — keying on the name alone would serve one prefix's bytes
        # for the other's lookup.
        self._cache: dict[tuple[str, str], bytes | None] = {}
        # One-element list so namespaced() clones share the running total by
        # reference (an int attribute would be copied, letting each clone spend
        # the whole aggregate budget again).
        self._total_bytes: list[int] = [0]
        #: Sidecar names that resolved to bytes / that could not be resolved.
        self.loaded: list[str] = []
        self.missed: list[str] = []

    # -- resolver protocol --------------------------------------------------

    @property
    def parent(self) -> str:
        """Source prefix (trimesh reads this for cosmetic file paths only)."""
        return self._prefix

    def get(self, name: str) -> bytes:
        """Return the bytes for sidecar *name*.

        Raises:
            FileNotFoundError: If the name is refused, missing, oversized, or
                the fetch budget is exhausted. trimesh's OBJ/glTF loaders treat
                this as "no sidecar" and continue without materials.
        """
        cached = self._cache.get((self._prefix, name), ...)
        if cached is not ...:
            if cached is None:
                raise FileNotFoundError(f"Unresolvable sidecar asset: {name!r}")
            return cached

        data = self._fetch(name)
        self._cache[(self._prefix, name)] = data
        if data is None:
            self.missed.append(name)
            raise FileNotFoundError(f"Unresolvable sidecar asset: {name!r}")
        self.loaded.append(name)
        return data

    def write(self, name: str, data: Any) -> None:
        """Sidecar writes are not supported (reads only)."""
        raise NotImplementedError("S3SiblingResolver is read-only")

    def namespaced(self, namespace: str) -> S3SiblingResolver:
        """Return a resolver rooted at *namespace* under this prefix.

        Falls back to ``self`` when the namespace would escape the prefix.
        """
        root = resolve_sibling_key(self._prefix, namespace)
        if root is None:
            return self
        clone = S3SiblingResolver(
            self._client,
            self._bucket,
            f"{root}/_",
            max_fetches=self._max_fetches,
            max_bytes=self._max_bytes,
            max_total_bytes=self._max_total_bytes,
            log=self._log,
        )
        clone._cache = self._cache
        clone._total_bytes = self._total_bytes
        clone.loaded = self.loaded
        clone.missed = self.missed
        return clone

    def keys(self) -> list[str]:
        """Known sidecar names for THIS prefix (only what has been resolved)."""
        return [
            name
            for (prefix, name), data in self._cache.items()
            if prefix == self._prefix and data is not None
        ]

    def __getitem__(self, name: str) -> bytes:
        return self.get(name)

    def __contains__(self, name: str) -> bool:
        try:
            self.get(name)
        except (FileNotFoundError, TypeError):
            return False
        return True

    # -- internals ---------------------------------------------------------

    def _candidate_keys(self, name: str) -> list[str]:
        """Keys to try for *name*: the authored path, then its bare filename.

        Authoring tools bake absolute or deeply relative texture paths
        (``..\\textures\\body.png``) that do not survive an upload, while the
        files themselves usually land next to the model — so a basename retry
        inside the same prefix recovers the common case without ever leaving
        the source prefix.
        """
        keys: list[str] = []
        direct = resolve_sibling_key(self._prefix, name)
        if direct:
            keys.append(direct)
        cleaned = normalize_sibling_name(name) or ""
        basename = posixpath.basename(cleaned)
        if basename:
            fallback = resolve_sibling_key(self._prefix, basename)
            if fallback and fallback not in keys:
                keys.append(fallback)
        return keys

    def _fetch(self, name: str) -> bytes | None:
        """Fetch the first resolvable candidate key for *name*, else None."""
        candidates = self._candidate_keys(name)
        if not candidates:
            self._log.debug("model-proxy: refused sidecar name %r", name)
            return None
        if len(self._cache) >= self._max_fetches:
            self._log.warning(
                "model-proxy: sidecar fetch budget (%s) exhausted, skipping %r",
                self._max_fetches,
                name,
            )
            return None
        if self._total_bytes[0] >= self._max_total_bytes:
            self._log.warning(
                "model-proxy: aggregate sidecar budget (%s bytes) exhausted, skipping %r",
                self._max_total_bytes,
                name,
            )
            return None
        for key in candidates:
            data = self._get_object(key)
            if data is not None:
                self._total_bytes[0] += len(data)
                return data
        return None

    def _get_object(self, key: str) -> bytes | None:
        """Read ``key`` from S3, or None when missing/oversized/unreadable."""
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except Exception:  # noqa: BLE001 — a missing sidecar is not an error
            self._log.debug("model-proxy: sidecar not found: s3://%s/%s", self._bucket, key)
            return None
        size = response.get("ContentLength")
        if isinstance(size, int) and size > self._max_bytes:
            self._log.warning(
                "model-proxy: sidecar too large (%s bytes > %s), skipping s3://%s/%s",
                size,
                self._max_bytes,
                self._bucket,
                key,
            )
            return None
        body = response["Body"].read(self._max_bytes + 1)
        if len(body) > self._max_bytes:
            self._log.warning(
                "model-proxy: sidecar exceeded %s bytes, skipping s3://%s/%s",
                self._max_bytes,
                self._bucket,
                key,
            )
            return None
        return body
