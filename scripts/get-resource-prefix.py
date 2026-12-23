#!/usr/bin/env python3
"""Resolve the Media Lake resource prefix for an environment.

Prints the effective resource naming prefix, following the same precedence
the CDK ConfigManager uses (infra/config/config_manager.py):

  1. infra/deploy-config.yaml (or $MEDIALAKE_DEPLOY_CONFIG) -> environments.{env}.resource_prefix
  2. infra/deploy-config.yaml -> resource_prefix (global)
  3. infra/base-config.json   -> deployment.resource_prefix

There is deliberately NO hardcoded fallback: if none of the config sources
resolve, the script exits non-zero so callers fail loudly instead of silently
targeting resources under a wrong prefix.

Usage:
    python3 scripts/get-resource-prefix.py [environment]

Runs on stock python3 (stdlib only): deploy-config.yaml is parsed with PyYAML
when available, otherwise with a minimal line parser that understands the
generated file layout.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# MEDIALAKE_DEPLOY_CONFIG (an absolute path) points the CDK app at another file,
# such as the effective file scripts/resolve-deploy-config.py writes; follow it.
DEPLOY_CONFIG = Path(
    os.environ.get("MEDIALAKE_DEPLOY_CONFIG") or REPO_ROOT / "infra" / "deploy-config.yaml"
)
BASE_CONFIG = REPO_ROOT / "infra" / "base-config.json"


def parse_deploy_config_yaml(text: str) -> dict:
    """Parse deploy-config.yaml, preferring PyYAML with a minimal fallback.

    The fallback only extracts what this script needs: the top-level
    resource_prefix and each environment's optional resource_prefix.
    """
    try:
        import yaml

        return yaml.safe_load(text) or {}
    except ImportError:
        pass

    data: dict = {"environments": {}}
    current_env: str | None = None
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].rstrip()
        if not stripped:
            continue
        if match := re.fullmatch(r"resource_prefix:\s*[\"']?([\w-]+)[\"']?", stripped):
            data["resource_prefix"] = match.group(1)
        elif match := re.fullmatch(r"  ([a-z]{1,4}):", stripped):
            current_env = match.group(1)
            data["environments"][current_env] = {}
        elif current_env and (
            match := re.fullmatch(r"    resource_prefix:\s*[\"']?([\w-]+)[\"']?", stripped)
        ):
            data["environments"][current_env]["resource_prefix"] = match.group(1)
    return data


def resolve(environment: str) -> str:
    if DEPLOY_CONFIG.exists():
        try:
            deploy = parse_deploy_config_yaml(DEPLOY_CONFIG.read_text())
            env_prefix = (
                (deploy.get("environments") or {}).get(environment, {}).get("resource_prefix")
            )
            prefix = env_prefix or deploy.get("resource_prefix")
            if prefix:
                return str(prefix)
        except (OSError, ValueError):
            pass

    try:
        return json.loads(BASE_CONFIG.read_text())["deployment"]["resource_prefix"]
    except (OSError, KeyError, ValueError):
        # No fallback — fail loudly so callers never target a wrong prefix.
        print(
            "Error: could not resolve resource_prefix from "
            f"{DEPLOY_CONFIG} or {BASE_CONFIG}. Define 'resource_prefix' in "
            "one of them (or export RESOURCE_PREFIX and skip this script).",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    environment = sys.argv[1] if len(sys.argv) > 1 else "dev"
    print(resolve(environment))
