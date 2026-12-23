#!/usr/bin/env bash
# Run every versioned connector test suite in a separate pytest process.
#
# WHY ONE PROCESS PER CONNECTOR VERSION
# -------------------------------------
# Connector Lambdas deploy as independent, flat packages. Their handlers use
# package-local names such as `src.handler` and bare imports such as
# `from classifier import ...`. Loading multiple versions in one interpreter
# lets the first version claim those names in sys.modules, so later suites can
# silently test the wrong connector code.
#
# The runner also supplies each connector's root and src/ directory on
# PYTHONPATH, matching the deployed package layout. This is required by the
# s3/1.0.0 suite, which has no connector-local conftest; a raw monorepo-root
# invocation otherwise fails eight tests before handler behavior is exercised.
#
# Usage:
#   scripts/ci/connector-suites.sh                 # every connector/version
#   scripts/ci/connector-suites.sh s3              # every S3 version
#   scripts/ci/connector-suites.sh s3/1.0.0        # exact S3 version
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=lib/parallel.sh
. "$REPO_ROOT/scripts/ci/lib/parallel.sh"
CONNECTOR_ROOT="$REPO_ROOT/extensions/connectors"
SHARED_UTILITIES="$REPO_ROOT/layers/shared-utilities/python"
PER_SUITE_TIMEOUT="${PER_SUITE_TIMEOUT:-300}"

print_failure_detail() {
    local output="$1"
    if printf '%s' "$output" | grep -q 'short test summary info'; then
        printf '%s\n' "$output" | sed -n '/short test summary info/,$p' | head -n 40
    else
        printf '%s\n' "$output" | tail -n 40
    fi
}

validate_selectors() {
    local selector
    for selector in "$@"; do
        case "$selector" in
            */*)
                if [ ! -d "$CONNECTOR_ROOT/$selector/tests" ]; then
                    printf 'ERROR: no connector suite exists at %s\n' "$selector" >&2
                    return 1
                fi
                ;;
            *)
                if [ ! -d "$CONNECTOR_ROOT/$selector" ]; then
                    printf 'ERROR: no connector exists at %s\n' "$selector" >&2
                    return 1
                fi
                ;;
        esac
    done
}

discover_suites() {
    if [ "$#" -gt 0 ]; then
        local selector
        for selector in "$@"; do
            case "$selector" in
                */*) printf '%s\n' "$CONNECTOR_ROOT/$selector/tests" ;;
                *)
                    find "$CONNECTOR_ROOT/$selector" -mindepth 2 -maxdepth 2 \
                        -type d -name tests
                    ;;
            esac
        done
    else
        find "$CONNECTOR_ROOT" -mindepth 3 -maxdepth 3 -type d -name tests
    fi | sed "s|^$CONNECTOR_ROOT/||; s|/tests$||" | sort -u
}

if ! validate_selectors "$@"; then
    exit 2
fi

suites=()
while IFS= read -r suite; do
    [ -n "$suite" ] && suites+=("$suite")
done < <(discover_suites "$@")

if [ "${#suites[@]}" -eq 0 ]; then
    printf 'ERROR: no connector test suites were discovered.\n' >&2
    exit 2
fi

# Each suite in its own process, as many at once as the job has CPUs (CI_JOBS overrides).
run_unit() {
    local suite="$1" suite_root output status summary
    suite_root="$CONNECTOR_ROOT/$suite"
    output="$(
        cd "$suite_root" &&
            PYTHONPATH="$suite_root/src:$suite_root:$SHARED_UTILITIES" timeout "$PER_SUITE_TIMEOUT" \
                uv run --project "$REPO_ROOT/backend" --extra dev \
                python -m pytest tests -q -rf --no-cov 2>&1
    )"
    status=$?
    summary="$(printf '%s' "$output" \
        | grep -oE '[0-9]+ (passed|failed|skipped)|[0-9]+ errors?|no tests ran' | tr '\n' ' ')"
    [ -z "$summary" ] && summary="(no pytest summary; exit ${status})"
    if [ "$status" -eq 0 ]; then
        printf '%-34s ok         %s\n' "$suite" "$summary"
    else
        printf '%-34s FAILED     %s\n' "$suite" "$summary"
        printf '@@result fail %s\n' "$suite"
        print_failure_detail "$output"
    fi
}

jobs_n="$(ci_jobs 1024)"
printf 'Running %s connector suite(s), one process each, %s at a time.\n' "${#suites[@]}" "$jobs_n"
printf '%s\n' "-------------------------------------------------------------"
run_pool run_unit "$jobs_n" "${suites[@]}"
mapfile -t failures < <(pool_collect fail)
printf '%s\n' "-------------------------------------------------------------"
if [ "${#failures[@]}" -gt 0 ]; then
    printf 'FAIL: connector suite(s) failing: %s\n' "${failures[*]}"
    exit 1
fi
printf 'All connector suites are green.\n'
