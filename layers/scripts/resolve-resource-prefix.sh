#!/bin/bash
# Shared helper: resolve the deployment's resource prefix DYNAMICALLY.
#
# There is deliberately NO hardcoded fallback — a wrong prefix makes every
# derived CodeBuild project / layer / table name point at resources that do
# not exist (see the stale "ml-layer-*" templates this replaced).
#
# Resolution order:
#   1. $RESOURCE_PREFIX environment variable (always wins).
#   2. scripts/get-resource-prefix.py — the single source of truth that
#      mirrors the CDK ConfigManager hierarchy, INCLUDING per-environment
#      overrides (environments.{env}.resource_prefix), the global
#      resource_prefix in infra/deploy-config.yaml, and
#      infra/base-config.json.
#   3. Error (non-zero exit, message on stderr).
#
# Usage (from a sibling script):
#   source "$(dirname "$0")/resolve-resource-prefix.sh"
#   RESOURCE_PREFIX="$(resolve_resource_prefix "${ENVIRONMENT}")" || exit 1

resolve_resource_prefix() {
    if [[ -n "${RESOURCE_PREFIX:-}" ]]; then
        echo "${RESOURCE_PREFIX}"
        return 0
    fi

    local helper_dir repo_root environment
    helper_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    repo_root="$(cd "${helper_dir}/../.." && pwd)"
    # Environment from $1, else the caller's ENVIRONMENT variable, else dev —
    # needed because deploy-config.yaml may override resource_prefix per env.
    environment="${1:-${ENVIRONMENT:-dev}}"

    # Delegate to the canonical resolver (fails loudly with its own message).
    python3 "${repo_root}/scripts/get-resource-prefix.py" "${environment}"
}
