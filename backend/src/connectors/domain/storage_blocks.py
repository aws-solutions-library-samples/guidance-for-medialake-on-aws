"""The three blocks a type declares about where its files live and how it is set up.

* ``landing_bucket``: the connector copies into a bucket Media Lake makes for it; the
  block names the published worker that registers each copy as an asset.
* ``source_storage``: where the files come from, for the record-only source root and the
  Original location. Each value names one of the type's own settings.
* ``setup``: the customer deploys a template before the connector can work. The block
  names the template's folder, the values the template needs from Media Lake, the
  secrets shown once, and the settings the customer types back after the deploy.

:mod:`domain.declaration` parses these (``declaration_of``) and re-exports the classes.
Nothing here names a connector type: ``provider`` is a value in a closed list, and
``from`` is a closed list of facts the platform knows about a connector.

Pure: no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from shared_utilities.parameters import Parameter, ParameterType

__all__ = [
    "FROM_FACTS",
    "SECRET_FROM",
    "SETTING_FROM_PREFIX",
    "SETUP_KINDS",
    "SOURCE_PROVIDERS",
    "LandingBucket",
    "Setup",
    "SetupSecret",
    "SetupValue",
    "SourceStorage",
    "parse_landing_bucket",
    "parse_setup",
    "parse_source_storage",
]


class BlockError(ValueError):
    """A block in a shape the platform rejects. ``declaration`` re-raises it as its own error."""


#: Where a source's files live, as the record-only source root names it.
SOURCE_PROVIDERS = ("gcs", "azure-blob", "box")

#: How the customer gets the template: read from the public repo, or downloaded filled in.
SETUP_KINDS = ("git", "file")

#: The facts the platform knows about a connector, which a setup value may take.
FROM_FACTS = (
    "aws_account_id",
    "aws_region",
    "role_name",
    "role_arn",
    "endpoint_url",
    "connector_short_id",
    "oidc_issuer_url",
)
#: ``setting:<name>`` takes the value of one of the connector's own declared settings.
SETTING_FROM_PREFIX = "setting:"
#: What a secret may come from.
SECRET_FROM = ("webhook_key",)

_TYPE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MAX_PATH = 200
_MAX_ITEMS = 32
_LANDING_KEYS = frozenset({"ingest"})
_INGEST_KEYS = frozenset({"connector", "version"})
_SOURCE_KEYS = frozenset({"provider", "bucket", "account"})
_SETUP_KEYS = frozenset({"kind", "path", "values", "pack", "secrets", "outputs"})
_ITEM_KEYS = frozenset({"name", "from"})


@dataclass(frozen=True)
class LandingBucket:
    """The published worker that registers each copy made into the landing bucket."""

    ingest_connector: str
    ingest_version: str

    def as_wire(self) -> dict[str, Any]:
        return {"ingest": {"connector": self.ingest_connector, "version": self.ingest_version}}


@dataclass(frozen=True)
class SourceStorage:
    """Where a type's files come from: the provider and the settings naming the place."""

    provider: str
    #: The setting that holds the bucket or container name.
    bucket: str | None = None
    #: The setting that holds the project or storage account.
    account: str | None = None

    def resolve(self, config: Mapping[str, Any]) -> dict[str, Any]:
        """``{provider, bucket?, account?}`` with the values of the named settings.

        A setting that is missing, not a string or empty leaves its key out.
        """
        out: dict[str, Any] = {"provider": self.provider}
        for key, setting in (("bucket", self.bucket), ("account", self.account)):
            value = config.get(setting) if setting else None
            if isinstance(value, str) and value.strip():
                out[key] = value.strip()
        return out

    def as_wire(self) -> dict[str, Any]:
        wire: dict[str, Any] = {"provider": self.provider}
        if self.bucket:
            wire["bucket"] = self.bucket
        if self.account:
            wire["account"] = self.account
        return wire


@dataclass(frozen=True)
class SetupValue:
    """One value the customer's template needs from Media Lake."""

    name: str
    #: A name in :data:`FROM_FACTS`, or ``setting:<declared setting>``.
    source: str

    @property
    def setting(self) -> str | None:
        """The setting this value reads, when it comes from one."""
        if self.source.startswith(SETTING_FROM_PREFIX):
            return self.source[len(SETTING_FROM_PREFIX) :]
        return None


@dataclass(frozen=True)
class SetupSecret:
    """A secret shown to the customer once."""

    name: str
    source: str


@dataclass(frozen=True)
class Setup:
    """The customer-side setup a type needs before its connector can work."""

    kind: str
    #: Folder beside ``template.yaml``: relative, no ``..``.
    path: str
    values: tuple[SetupValue, ...] = ()
    #: When set, every value is also given as one base64 JSON value of this name.
    pack: str | None = None
    secrets: tuple[SetupSecret, ...] = ()
    #: Settings the customer types back after the deploy.
    outputs: tuple[str, ...] = ()

    def as_wire(self) -> dict[str, Any]:
        wire: dict[str, Any] = {
            "kind": self.kind,
            "path": self.path,
            "values": [{"name": v.name, "from": v.source} for v in self.values],
            "secrets": [{"name": s.name, "from": s.source} for s in self.secrets],
            "outputs": list(self.outputs),
        }
        if self.pack:
            wire["pack"] = self.pack
        return wire


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------


def _object(raw: Any, keys: frozenset[str], where: str) -> Mapping[str, Any]:
    if not isinstance(raw, Mapping):
        raise BlockError(f"{where} must be an object")
    unknown = sorted(set(raw) - keys)
    if unknown:
        raise BlockError(f"{where} has unknown keys: {unknown}")
    return raw


def parse_landing_bucket(raw: Any) -> LandingBucket | None:
    if raw is None:
        return None
    block = _object(raw, _LANDING_KEYS, "landing_bucket")
    ingest = _object(block.get("ingest"), _INGEST_KEYS, "landing_bucket.ingest")
    connector = ingest.get("connector")
    version = ingest.get("version")
    if not isinstance(connector, str) or not _TYPE_NAME.match(connector):
        raise BlockError("landing_bucket.ingest.connector must be a connector type name")
    if not isinstance(version, str) or not _VERSION.match(version):
        raise BlockError("landing_bucket.ingest.version must be a version such as 1.1.0")
    return LandingBucket(ingest_connector=connector, ingest_version=version)


def parse_source_storage(raw: Any, parameters: Sequence[Parameter]) -> SourceStorage | None:
    if raw is None:
        return None
    block = _object(raw, _SOURCE_KEYS, "source_storage")
    provider = block.get("provider")
    if provider not in SOURCE_PROVIDERS:
        raise BlockError(f"source_storage.provider must be one of {list(SOURCE_PROVIDERS)}")
    by_name = {p.name: p for p in parameters}
    names: dict[str, str | None] = {}
    for key in ("bucket", "account"):
        name = block.get(key)
        if name is not None:
            param = by_name.get(name) if isinstance(name, str) else None
            if param is None or param.type is not ParameterType.TEXT:
                raise BlockError(f"source_storage.{key} must name a top-level text setting")
        names[key] = name
    return SourceStorage(provider=provider, bucket=names["bucket"], account=names["account"])


def _path(raw: Any) -> str:
    if not isinstance(raw, str) or not raw or len(raw) > _MAX_PATH:
        raise BlockError(f"setup.path must be a folder name of 1 to {_MAX_PATH} characters")
    if raw.startswith("/"):
        raise BlockError("setup.path must not start with /")
    segments = raw[:-1].split("/") if raw.endswith("/") else raw.split("/")
    for segment in segments:
        if segment in ("..", ".") or not _PATH_SEGMENT.match(segment):
            raise BlockError(
                "setup.path must be relative folder names of letters, digits, . _ -; "
                'no ".." or empty parts'
            )
    return raw


def _items(raw: Any, field: str) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > _MAX_ITEMS:
        raise BlockError(f"{field} must be a list of at most {_MAX_ITEMS}")
    return [_object(item, _ITEM_KEYS, f"{field}[{i}]") for i, item in enumerate(raw)]


def _item_name(item: Mapping[str, Any], where: str, seen: set[str]) -> str:
    name = item.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise BlockError(f"{where}.name must be a name of letters, digits and _")
    if name in seen:
        raise BlockError(f"{where}.name {name!r} is used twice in setup")
    seen.add(name)
    return name


def parse_setup(
    raw: Any,
    parameters: Sequence[Parameter],
    capabilities: Sequence[str],
    *,
    key_secret_exists: bool,
) -> Setup | None:
    """Parse the ``setup`` block; the ``setup`` capability and the block come together.

    ``key_secret_exists``: whether the connector has a key secret of its own, which a
    secret's ``from: webhook_key`` reads (a ``notify`` type that does not keep its keys
    on an integration).
    """
    has_capability = "setup" in capabilities
    if raw is None:
        if has_capability:
            raise BlockError("the setup capability needs a setup block")
        return None
    if not has_capability:
        raise BlockError("a setup block needs the setup capability")
    block = _object(raw, _SETUP_KEYS, "setup")
    kind = block.get("kind")
    if kind not in SETUP_KINDS:
        raise BlockError(f"setup.kind must be one of {list(SETUP_KINDS)}")
    path = _path(block.get("path"))
    declared = {p.name for p in parameters}
    seen: set[str] = set()

    values: list[SetupValue] = []
    for i, item in enumerate(_items(block.get("values"), "setup.values")):
        where = f"setup.values[{i}]"
        name = _item_name(item, where, seen)
        source = item.get("from")
        if not isinstance(source, str):
            raise BlockError(f"{where}.from must be a string")
        if source.startswith(SETTING_FROM_PREFIX):
            if source[len(SETTING_FROM_PREFIX) :] not in declared:
                raise BlockError(f"{where}.from names {source!r}, which is not a declared setting")
        elif source not in FROM_FACTS:
            raise BlockError(
                f"{where}.from must be one of {list(FROM_FACTS)} or setting:<declared setting>"
            )
        values.append(SetupValue(name=name, source=source))

    secrets: list[SetupSecret] = []
    for i, item in enumerate(_items(block.get("secrets"), "setup.secrets")):
        where = f"setup.secrets[{i}]"
        name = _item_name(item, where, seen)
        source = item.get("from")
        if source not in SECRET_FROM:
            raise BlockError(f"{where}.from must be one of {list(SECRET_FROM)}")
        if not key_secret_exists:
            raise BlockError(f"{where}: the connector has no key of its own to show")
        secrets.append(SetupSecret(name=name, source=source))

    pack = block.get("pack")
    if pack is not None:
        if not isinstance(pack, str) or not _NAME.match(pack):
            raise BlockError("setup.pack must be a name of letters, digits and _")
        if pack in seen:
            raise BlockError(f"setup.pack {pack!r} is also a value or secret name")
        if not values:
            raise BlockError("setup.pack needs at least one value")

    outputs = block.get("outputs")
    if outputs is None:
        outputs = []
    if not isinstance(outputs, list) or len(outputs) > _MAX_ITEMS:
        raise BlockError(f"setup.outputs must be a list of at most {_MAX_ITEMS} setting names")
    for name in outputs:
        if not isinstance(name, str) or name not in declared:
            raise BlockError(f"setup.outputs names {name!r}, which is not a declared setting")
    if len(set(outputs)) != len(outputs):
        raise BlockError("setup.outputs lists a setting twice")

    return Setup(
        kind=kind,
        path=path,
        values=tuple(values),
        pack=pack,
        secrets=tuple(secrets),
        outputs=tuple(outputs),
    )
