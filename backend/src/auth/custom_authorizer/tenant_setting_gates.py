"""The tenant settings the authorizer enforces, read through one shared reader.

Two places ask: ``APIKeyStrategy.authenticate`` (a request that authenticates with an API key)
and the handler's create/rotate gate (``route_permissions.ROUTE_TENANT_SETTING_GATES``). Both use
:func:`tenant_setting_enabled`, so a tenant's row is read once per cache window by this
container, whichever of the two asks first.

Where the value lives and how long it is cached: see ``tenant_settings.py``. The cache is 60
seconds, so turning a setting off takes up to a minute to be seen by a container that has
already read it "on". Nothing else caches in front of it: the API Gateway authorizer result
cache is off (``AuthorizerResultTtlInSeconds`` is 0) and the API-key record is read on every
request.

Fail closed. A setting that cannot be read, holds a value that is not a boolean, or is not one
this module knows answers ``False`` (the safe value is "off"): no API key works and no key is
created or rotated while the setting is unreadable.
"""

import os

import boto3
from aws_lambda_powertools import Logger
from botocore.config import Config

from tenant_settings import API_KEYS_SETTING, TenantSettingsReader

logger = Logger(child=True)

#: Env var holding the config table name (the Tenants service's table).
TENANTS_TABLE_ENV = "TENANTS_TABLE_NAME"

#: The setting names a route may be gated on. ``route_permissions.ROUTE_TENANT_SETTING_GATES``
#: values must all be in here (guarded by ``tests/test_api_keys_off.py``).
KNOWN_SETTINGS = frozenset({API_KEYS_SETTING})

#: Sub-second connect and read, no SDK retries: the same bounds as the Collections reads in the
#: authorizer. This is on the request path of every API-key call.
_BOTO_CONFIG = Config(
    connect_timeout=0.3,
    read_timeout=0.8,
    retries={"max_attempts": 0},
)

_reader: TenantSettingsReader | None = None


def _build_reader() -> TenantSettingsReader:
    resource = boto3.resource("dynamodb", config=_BOTO_CONFIG)
    return TenantSettingsReader(resource, os.environ.get(TENANTS_TABLE_ENV, ""))


def tenant_setting_enabled(setting: str, tenant_id: str) -> bool:
    """Whether ``setting`` is on for the tenant. ``False`` when it cannot be known.

    Never raises.
    """
    global _reader  # noqa: PLW0603
    if setting not in KNOWN_SETTINGS:
        logger.error("Unknown tenant setting asked for — refusing", extra={"setting": setting})
        return False
    try:
        if _reader is None:
            _reader = _build_reader()
        return _reader.api_keys_enabled(tenant_id)
    except Exception:  # noqa: BLE001 - fail closed: the safe value is off
        logger.error("Tenant setting reader failed — refusing", exc_info=True)
        return False
