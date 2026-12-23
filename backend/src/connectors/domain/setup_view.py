"""What the customer is shown to set up a connector: the body of ``GET /connectors/{id}/setup``.

The view is built from the type's ``setup`` declaration (:class:`domain.storage_blocks.Setup`)
alone, so it names no connector type: the template to deploy, the values it needs from Media
Lake, the secrets (by name only: a secret is shown once, when it is made, never read back
here), and the settings the customer types back after the deploy.

::

    {provider, kind,
     template: {repo, path, ref} | {download: true},
     values: [{name, value}],
     pack?: {name, value},
     secrets: [name],
     outputs: [{name, set: bool}]}

``facts`` carries what the platform knows about the connector, keyed by the closed
:data:`domain.storage_blocks.FROM_FACTS` list (``aws_account_id``, ``aws_region``,
``role_name``, ``role_arn``, ``endpoint_url``, ``connector_short_id``,
``oidc_issuer_url``), plus ``template_repo``, ``template_ref`` and, optionally,
``template_dir`` (the type definition's folder in the repository) for a ``git`` template,
and ``template_published`` (``"true"``) for a ``file`` template: ``download`` is true only
when the published file exists.
A secret is never a fact: the key of ``facts`` that names one is refused.

Pure: no I/O.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from typing import Any

from .storage_blocks import FROM_FACTS, SECRET_FROM, SETTING_FROM_PREFIX, Setup

__all__ = ["TEMPLATE_PUBLISHED_FACT", "SetupViewInvalid", "pack", "setup_view"]

#: The fact (``"true"``) that the type's package published its customer file for the
#: connector's version. Only a ``file`` kind reads it.
TEMPLATE_PUBLISHED_FACT = "template_published"


class SetupViewInvalid(ValueError):
    """The view cannot be built from this declaration, record and facts."""


def pack(values: Mapping[str, str]) -> str:
    """One value for a template parameter: the values as compact JSON, base64 encoded.

    Keys keep the order given (the declaration's), so the same connector always gives the
    same string.
    """
    raw = json.dumps(dict(values), separators=(",", ":"), ensure_ascii=False)
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _config(record: Mapping[str, Any]) -> Mapping[str, Any]:
    config = record.get("config")
    return config if isinstance(config, Mapping) else {}


def _setting_text(config: Mapping[str, Any], name: str) -> str:
    value = config.get(name)
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int, float)):
        return str(value)
    raise SetupViewInvalid(f"setting {name!r} is not a plain value a template can take")


def _fact(facts: Mapping[str, Any], name: str) -> str:
    value = facts.get(name)
    if not isinstance(value, str) or not value:
        raise SetupViewInvalid(f"the fact {name!r} is missing")
    return value


def _value(source: str, config: Mapping[str, Any], facts: Mapping[str, Any]) -> str:
    if source in FROM_FACTS:
        return _fact(facts, source)
    if source.startswith(SETTING_FROM_PREFIX) and len(source) > len(SETTING_FROM_PREFIX):
        return _setting_text(config, source[len(SETTING_FROM_PREFIX) :])
    raise SetupViewInvalid(f"unknown value source {source!r}")


def _template(setup: Setup, facts: Mapping[str, Any]) -> dict[str, Any]:
    if setup.kind == "file":
        # True only when the version's package published the file (the route looks once,
        # at the object store, and says so in this fact).
        return {"download": facts.get(TEMPLATE_PUBLISHED_FACT) == "true"}
    if setup.kind != "git":
        raise SetupViewInvalid(f"unknown setup kind {setup.kind!r}")
    directory = facts.get("template_dir")
    path = setup.path
    if isinstance(directory, str) and directory:
        path = f"{directory.strip('/')}/{setup.path}"
    return {
        "repo": _fact(facts, "template_repo"),
        "path": path,
        "ref": _fact(facts, "template_ref"),
    }


def setup_view(
    record: Mapping[str, Any], declaration: Any, facts: Mapping[str, Any]
) -> dict[str, Any]:
    """The setup steps and values for one connector, or :class:`SetupViewInvalid`."""
    setup: Setup | None = getattr(declaration, "setup", None)
    if setup is None:
        raise SetupViewInvalid("this connector type has no setup")
    leaked = sorted(set(facts) & set(SECRET_FROM))
    if leaked:
        raise SetupViewInvalid(f"facts must not carry a secret: {leaked}")
    config = _config(record)
    values = [{"name": v.name, "value": _value(v.source, config, facts)} for v in setup.values]
    storage = getattr(declaration, "source_storage", None)
    view: dict[str, Any] = {
        "provider": storage.provider if storage is not None else None,
        "kind": setup.kind,
        "template": _template(setup, facts),
        "values": values,
        # Names only. A secret is shown once, when the platform makes it.
        "secrets": [s.name for s in setup.secrets],
        "outputs": [
            {"name": name, "set": _setting_text(config, name) != ""} for name in setup.outputs
        ],
    }
    if setup.pack:
        view["pack"] = {"name": setup.pack, "value": pack({v["name"]: v["value"] for v in values})}
    return view
