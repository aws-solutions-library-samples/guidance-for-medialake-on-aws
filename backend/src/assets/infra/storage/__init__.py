"""Storage provider adapters, one module per provider (``domain/storage.py`` is the port).

:func:`provider_for` picks the adapter for a root. Callers then branch on
``provider.capabilities(root)``, never on the provider's name.
"""

from __future__ import annotations

from domain.storage import StorageProvider, UnsupportedProvider
from domain.storage_roots import StorageRoot

_providers: dict[str, StorageProvider] = {}


def provider_for(root: StorageRoot) -> StorageProvider:
    """The adapter for ``root``'s provider.

    Raises:
        UnsupportedProvider: no adapter is installed for the provider, or ``root`` is a
            source root (a record of where files came from: never read for bytes,
            whatever its provider).
    """
    if root.is_source:
        raise UnsupportedProvider(f"storage root {root.root_id!r} is a source record")
    name = root.locator.provider
    if name not in _providers:
        if name == "s3":
            from infra.storage.s3 import S3StorageProvider

            _providers[name] = S3StorageProvider()
        else:
            raise UnsupportedProvider(f"no storage adapter for provider {name!r}")
    return _providers[name]
