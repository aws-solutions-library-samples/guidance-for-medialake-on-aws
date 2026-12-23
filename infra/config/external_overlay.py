"""Overlay an external deploy config (fetched from S3) over the local one.

The external file has the same shape as ``deploy-config.yaml`` and WINS over the
local (or pipeline-generated) file on every setting: resource prefix, Region,
account, the initial user and everything else. This module is pure: it takes two
plain dicts and returns the effective dict plus a report. Fetching, validation
through ``ConfigManager`` and writing the result live in
``scripts/resolve-deploy-config.py``.

Why a plain deep merge is not enough
------------------------------------
``ConfigManager.get_config`` applies ``environments.<env>.config_overrides`` LAST,
after the typed blocks (``connector_sync``, ``cognito``, ...) and the scalar
fields (``resource_prefix``, ``alarm_email``, ...). So a LOCAL ``config_overrides``
entry would beat an EXTERNAL typed block that sets the same setting, and a local
per-environment ``resource_prefix`` or tag would beat an external top-level one.
:func:`apply_external_overlay` removes those local entries before merging, and
reports each one it removed.

Resource prefix
---------------
A prefix can be set in three places; today the last of these wins:
top-level ``resource_prefix`` < ``environments.<env>.resource_prefix`` <
``environments.<env>.config_overrides.deployment.resource_prefix``. Both files are
folded into the single per-environment ``resource_prefix`` first (same order), so
the CDK app and the scripts that read the YAML directly
(``scripts/get-resource-prefix.py``, ``scripts/post-deploy-health-check.py``)
always agree on the prefix.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any

from config.errors import ConfigurationError
from config.merger import ConfigMerger

#: Where each ``environments.<env>`` field lands in the merged configuration, i.e.
#: the path a ``config_overrides`` entry would use to set the same thing. ``None``
#: means the field never reaches the merged configuration (nothing to prune).
#: tests/unit/config/test_external_overlay.py fails when EnvironmentConfig gains a
#: field this map does not name, so a new field cannot silently lose to a local
#: override.
ENV_FIELD_TO_MERGED_PATH: dict[str, tuple[str, ...] | None] = {
    "aws_region": None,
    "account_id": None,
    "cognito": ("cognito",),
    "resource_prefix": ("deployment", "resource_prefix"),
    "integrations_cmk_arn": ("integrations", "cmk_arn"),
    "agents_live_check_fixtures_enabled": ("agents", "live_check_fixtures_enabled"),
    "alarm_email": ("deployment", "alarm_email"),
    "interface_agent_model_id": ("agents", "interface_agent_model_id"),
    "default_claude_model": ("agents", "default_claude_model"),
    "bedrock_geography": ("agents", "bedrock_geography"),
    "s3_access_logging": ("s3_access_logging",),
    "cloudfront": ("cloudfront_edge",),
    "webhooks": ("webhooks",),
    "mcp_access": ("mcp_access",),
    "entities": ("entities",),
    "search_telemetry": ("search_telemetry",),
    "neptune": ("neptune",),
    "downloads": ("downloads",),
    "asset_versions": ("asset_versions",),
    "mediaconvert": ("mediaconvert",),
    "connector_sync": ("connector_sync",),
    "connectors": ("connectors",),
    "reframe": ("reframe",),
    "network": ("network",),
    "tags": ("tags",),
    "config_overrides": None,
}

#: The initial user's fields: each must end up set, from the external file or else
#: from the local file (the pipeline writes the CloudFormation inputs there).
INITIAL_USER_FIELDS: tuple[str, ...] = ("email", "first_name", "last_name")

_PREFIX_OVERRIDE_PATH: tuple[str, ...] = ("config_overrides", "deployment", "resource_prefix")


@dataclass
class OverlayReport:
    """What the overlay did. Key paths only, never values (they may be sensitive)."""

    #: Dotted paths whose effective value differs from the local file.
    changed: list[str] = field(default_factory=list)
    #: Local entries removed so the external file wins (dotted paths).
    pruned: list[str] = field(default_factory=list)
    #: Environments the external file applies to.
    environments: list[str] = field(default_factory=list)


def _error(message: str, path: str, suggestion: str | None = None) -> ConfigurationError:
    return ConfigurationError(message, field_path=f"external:{path}", suggestion=suggestion)


def _reject_nulls(value: Any, path: str = "") -> None:
    """An empty YAML key is ``None``, and ``None`` blanks the value it merges over."""
    if value is None:
        raise _error(
            f"external deploy config sets '{path or '<root>'}' to null",
            path,
            "Give it a value or remove the key; an empty value would blank the setting",
        )
    if isinstance(value, dict):
        for key, child in value.items():
            _reject_nulls(child, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_nulls(child, f"{path}[{index}]")


def _get(data: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = data
    for key in path:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def _delete(data: dict[str, Any], path: tuple[str, ...]) -> bool:
    """Delete ``path`` and drop dicts it leaves empty. True if something was removed."""
    if not path:
        return False
    parents: list[tuple[dict[str, Any], str]] = []
    node: Any = data
    for key in path[:-1]:
        if not isinstance(node, dict) or not isinstance(node.get(key), dict):
            return False
        parents.append((node, key))
        node = node[key]
    if not isinstance(node, dict) or path[-1] not in node:
        return False
    del node[path[-1]]
    for parent, key in reversed(parents):
        if parent[key] == {}:
            del parent[key]
    return True


def _leaf_paths(value: Any, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    """Paths to every non-dict value (lists are leaves: a list replaces whole)."""
    if isinstance(value, dict) and value:
        paths: list[tuple[str, ...]] = []
        for key, child in value.items():
            paths.extend(_leaf_paths(child, (*prefix, str(key))))
        return paths
    return [prefix]


def _prune_shadowing(overrides: dict[str, Any], path: tuple[str, ...]) -> tuple[str, ...] | None:
    """Remove the ``overrides`` entry that would set ``path`` after the external file.

    That is ``path`` itself (with anything under it), or a non-dict value at one of
    its ancestors (which would replace the whole section). Returns the removed path.
    """
    node: Any = overrides
    for depth, key in enumerate(path):
        if not isinstance(node, dict) or key not in node:
            return None
        if depth == len(path) - 1 or not isinstance(node[key], dict):
            removed = path[: depth + 1]
            _delete(overrides, removed)
            return removed
        node = node[key]
    return None


def _fold_prefix(env: dict[str, Any], top_prefix: str | None) -> None:
    """Fold the three prefix places into ``env['resource_prefix']`` (highest wins)."""
    override = _get(env, _PREFIX_OVERRIDE_PATH)
    prefix = override or env.get("resource_prefix") or top_prefix
    if override is not None:
        _delete(env, _PREFIX_OVERRIDE_PATH)
    if prefix:
        env["resource_prefix"] = prefix


def _normalise(config: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(config)
    environments = out.get("environments") or {}
    if not isinstance(environments, dict):
        raise _error("'environments' must be a mapping", "environments")
    for env in environments.values():
        if isinstance(env, dict):
            _fold_prefix(env, out.get("resource_prefix"))
    return out


def _diff_paths(before: Any, after: Any, prefix: str = "") -> list[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        paths: list[str] = []
        for key in sorted(set(before) | set(after), key=str):
            child = f"{prefix}.{key}" if prefix else str(key)
            if key not in before or key not in after:
                paths.append(child)
            else:
                paths.extend(_diff_paths(before[key], after[key], child))
        return paths
    return [] if before == after else [prefix or "<root>"]


def apply_external_overlay(
    local: dict[str, Any], external: dict[str, Any]
) -> tuple[dict[str, Any], OverlayReport]:
    """Return ``(effective deploy config, report)`` with ``external`` winning.

    Raises:
        ConfigurationError: The external file has a null value, is not a mapping,
            names an environment the local file does not deploy, or the initial
            user still lacks a field after the merge.
    """
    if not isinstance(external, dict):
        raise _error("external deploy config must be a mapping", "<root>")
    _reject_nulls(external)

    local_n = _normalise(local)
    external_n = _normalise(external)
    local_envs: dict[str, Any] = local_n.get("environments") or {}
    # Attached to external_n, so the top-level values pushed down below reach the
    # merge even when the external file has no environments block of its own.
    external_envs: dict[str, Any] = external_n.setdefault("environments", {})

    unknown = sorted(set(external_envs) - set(local_envs))
    if unknown:
        raise _error(
            f"external deploy config names environment(s) {', '.join(unknown)} that this "
            f"deploy does not define (it has: {', '.join(sorted(local_envs)) or 'none'})",
            "environments",
            "An external file may change an environment but not add one",
        )

    report = OverlayReport(environments=sorted(local_envs))
    top_prefix = external_n.get("resource_prefix")
    top_tags: dict[str, Any] = external_n.get("tags") or {}

    for name, local_env in local_envs.items():
        if not isinstance(local_env, dict):
            continue
        ext_env: dict[str, Any] = copy.deepcopy(external_envs.get(name) or {})

        # External top level beats local per-environment values, so push it down.
        if top_prefix and "resource_prefix" not in ext_env:
            ext_env["resource_prefix"] = top_prefix
        if top_tags:
            ext_env["tags"] = {**top_tags, **(ext_env.get("tags") or {})}

        # Remove local config_overrides entries that would shadow an external value.
        local_overrides = local_env.get("config_overrides")
        if isinstance(local_overrides, dict) and local_overrides:
            for field_name, value in ext_env.items():
                merged_path = ENV_FIELD_TO_MERGED_PATH.get(field_name)
                if merged_path is None:
                    continue
                for leaf in _leaf_paths(value):
                    removed = _prune_shadowing(local_overrides, (*merged_path, *leaf))
                    if removed:
                        report.pruned.append(
                            f"environments.{name}.config_overrides.{'.'.join(removed)}"
                        )
            if not local_overrides:
                del local_env["config_overrides"]

        if ext_env:
            external_envs[name] = ext_env

    effective = ConfigMerger.deep_merge(local_n, external_n)

    for name, env in (effective.get("environments") or {}).items():
        user = _get(env, ("cognito", "initial_user")) or {}
        missing = [f for f in INITIAL_USER_FIELDS if not str(user.get(f) or "").strip()]
        if missing:
            raise _error(
                f"environment '{name}' has no initial user {', '.join(missing)}",
                f"environments.{name}.cognito.initial_user",
                "Set it in the external deploy config, or pass the InitialUser* "
                "pipeline parameters",
            )

    report.changed = _diff_paths(_normalise(local), effective)
    return effective, report
