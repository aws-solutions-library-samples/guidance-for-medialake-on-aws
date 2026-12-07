#!/usr/bin/env bash
#
# CI change-control gate for the contracts library.
#
# When any watched schema, fixture, error definition, or health-vocabulary
# definition under contracts/ changes,
# every consumer registered in contracts/consumers.json must have its
# conformance suite executed. This script:
#
#   1. Detects whether watched contract files changed (vs a base ref, or
#      always runs with --all / when no git range is resolvable).
#   2. Reads consumers.json and runs each consumer's conformance command.
#   3. Fails if any suite fails, or if consumers.json lists no consumers.
#
# Usage:
#   scripts/validate-consumers.sh [--all] [--base <git-ref>]
#   scripts/validate-consumers.sh --print-watch
#
#   --all          Run every consumer suite regardless of what changed.
#   --base <ref>   Diff against <ref> to decide whether contracts changed
#                  (default: origin/main, falling back to HEAD~1).
#   --print-watch  Print the git pathspecs change detection uses, and exit.
#
# WHAT IS WATCHED comes from consumers.json's "watch" list and nowhere else.
# It used to be two hand-copied pathspec lists in this script (one for the
# committed diff, one for uncommitted work) beside the manifest's own list, and
# the three drifted: contracts/schema/** and docs/api/schema.yaml were
# watched by the manifest and by neither copy here, so a change to either ran
# no consumer. Each entry is passed to git with :(glob) magic, so "**" and "*"
# mean what they mean in the manifest ("*" does not cross a "/").
# consumers.json itself is always watched: registering a consumer or changing
# the watch list is a contract change.
#
# Requires: git, jq, bash (3.2+: no mapfile). Individual conformance commands
# additionally require uv (Python suites) and node/npm (JS suite).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONTRACTS_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${CONTRACTS_DIR}/.." && pwd)"
MANIFEST="${CONTRACTS_DIR}/consumers.json"

RUN_ALL=false
PRINT_WATCH=false
BASE_REF="${CONTRACTS_BASE_REF:-origin/main}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --all) RUN_ALL=true; shift ;;
    --base) BASE_REF="$2"; shift 2 ;;
    --print-watch) PRINT_WATCH=true; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

command -v jq >/dev/null 2>&1 || { echo "ERROR: jq is required" >&2; exit 2; }
[[ -f "${MANIFEST}" ]] || { echo "ERROR: ${MANIFEST} not found" >&2; exit 2; }

# --- 0. The watch list, from the manifest ------------------------------------

if ! jq -e '(.watch | type == "array") and (.watch | length > 0)
            and all(.watch[]; type == "string" and length > 0)' \
    "${MANIFEST}" >/dev/null; then
  echo "ERROR: ${MANIFEST} must carry a non-empty \"watch\" array of path globs" >&2
  exit 2
fi

WATCH=()
while IFS= read -r entry; do
  WATCH+=(":(glob)${entry}")
done < <(jq -r '.watch[]' "${MANIFEST}")
WATCH+=(":(glob)contracts/consumers.json")

if [[ "${PRINT_WATCH}" == "true" ]]; then
  printf '%s\n' "${WATCH[@]}"
  exit 0
fi

# --- 1. Did any watched contract file change? -------------------------------

contracts_changed() {
  local diff_base="${BASE_REF}"
  if ! git -C "${REPO_ROOT}" rev-parse --verify --quiet "${diff_base}" >/dev/null; then
    diff_base="HEAD~1"
  fi
  if ! git -C "${REPO_ROOT}" rev-parse --verify --quiet "${diff_base}" >/dev/null; then
    # No usable base (shallow clone, first commit): fail safe — run everything.
    return 0
  fi

  local changed
  changed="$(git -C "${REPO_ROOT}" diff --name-only "${diff_base}"...HEAD -- "${WATCH[@]}" || true)"
  # Uncommitted work counts too (untracked files included).
  changed+="$(git -C "${REPO_ROOT}" status --porcelain --untracked-files=all -- "${WATCH[@]}" || true)"
  [[ -n "${changed// /}" ]]
}

if [[ "${RUN_ALL}" != "true" ]] && ! contracts_changed; then
  echo "No contract schema/fixture changes detected vs ${BASE_REF} — skipping consumer conformance."
  exit 0
fi

# --- 2. Run every registered consumer's conformance suite -------------------

consumer_count="$(jq '.consumers | length' "${MANIFEST}")"
if [[ "${consumer_count}" -lt 1 ]]; then
  echo "ERROR: consumers.json registers no consumers" >&2
  exit 1
fi

echo "Contract change detected (or --all). Running conformance for ${consumer_count} registered consumer(s)."

failures=()
for i in $(seq 0 $((consumer_count - 1))); do
  id="$(jq -r ".consumers[$i].id" "${MANIFEST}")"
  cmd="$(jq -r ".consumers[$i].conformance.command" "${MANIFEST}")"
  cwd="$(jq -r ".consumers[$i].conformance.cwd // \"contracts\"" "${MANIFEST}")"

  echo ""
  echo "=== [${id}] (cd ${cwd}) ${cmd}"
  if (cd "${REPO_ROOT}/${cwd}" && bash -c "${cmd}"); then
    echo "=== [${id}] PASSED"
  else
    echo "=== [${id}] FAILED" >&2
    failures+=("${id}")
  fi
done

echo ""
if [[ ${#failures[@]} -gt 0 ]]; then
  echo "Consumer conformance FAILED for: ${failures[*]}" >&2
  exit 1
fi
echo "All ${consumer_count} registered consumers passed conformance."
