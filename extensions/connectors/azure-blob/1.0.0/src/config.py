"""The Azure Blob Storage connector's settings, read from ``CONNECTOR_CONFIG``.

The connectors service validates the settings against this version's template and puts them
in the worker's environment as ``CONNECTOR_CONFIG`` (JSON keyed by the declared names), at
provisioning and again whenever they change (``clientId`` is typed back by the customer after
the deployment, so it is absent until then). The shared settings (patterns, delete choice,
schedule, copy runs) are read by :func:`shared_utilities.copy_worker.settings.common_settings`;
this module adds the four that are Azure's own.

``Settings.source`` (the place a hint must name to be looked at) is ``{account}/{container}``:
a notice for another storage account or another container is dropped by the shared worker
before anything is read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from shared_utilities.copy_worker.settings import (
    ConfigError,
    Settings,
    common_settings,
    parse_json,
    text,
)

_GUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
_CONTAINER = re.compile(r"^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$")

#: The managed identity, federated credential and subscription the customer's template makes
#: are named from the connector's short id (design A.9).
SHORT_ID_LENGTH = 8


@dataclass(frozen=True)
class AzureConfig:
    settings: Settings
    tenant_id: str
    storage_account: str
    container: str
    #: The managed identity's client id, typed back after the deployment; ``None`` until then.
    client_id: str | None

    @property
    def source(self) -> str:
        return source_of(self.storage_account, self.container)


def source_of(storage_account: str, container: str) -> str:
    """What a hint names and the settings hold: the account and the container."""
    return f"{storage_account}/{container}"


def load(raw_json: str | None) -> AzureConfig:
    """Parse ``CONNECTOR_CONFIG``; raise :class:`ConfigError` when it is absent or unusable."""
    return config_from(parse_json(raw_json))


def load_settings(raw_json: str | None) -> Settings:
    return load(raw_json).settings


def config_from(raw: Mapping[str, Any]) -> AzureConfig:
    tenant_id = text(raw, "tenantId")
    account = text(raw, "storageAccount")
    container = text(raw, "container")
    if not _GUID.match(tenant_id):
        raise ConfigError("tenantId is not a directory (tenant) id")
    if not _ACCOUNT.match(account):
        raise ConfigError("storageAccount is not a storage account name")
    if not _CONTAINER.match(container):
        raise ConfigError("container is not a container name")
    client_id = raw.get("clientId")
    if client_id is not None and client_id != "":
        if not isinstance(client_id, str) or not _GUID.match(client_id.strip()):
            raise ConfigError("clientId is not a client id")
        client_id = client_id.strip()
    else:
        client_id = None
    return AzureConfig(
        settings=common_settings(raw, source=source_of(account, container)),
        tenant_id=tenant_id,
        storage_account=account,
        container=container,
        client_id=client_id,
    )


def short_id(connector_id: str) -> str:
    """The connector's short id: the first 8 characters of its id (a UUID, so lowercase hex)."""
    return connector_id[:SHORT_ID_LENGTH]
