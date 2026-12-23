#!/usr/bin/env bash
# Run every pipeline-node test suite: the shared cross-node checks, then each
# node's own suite in a separate pytest process.
#
# WHY THIS EXISTS
# ---------------
# `extensions/nodes/tests` (the shared cross-node convention checks) was the only
# node test CI ran. Each node ALSO has its own suite under
# `extensions/nodes/<node>/<version>/tests`, and there are 77 of them holding 113
# test files — none of which any job executed. That is where a node's handler
# logic is actually tested, so the effect was that node behaviour landed
# unverified while a green pipeline said otherwise.
#
# WHY ONE PROCESS PER NODE, NOT ONE PYTEST RUN
# --------------------------------------------
# Two collisions, both structural:
#
# 1. Every node's suite lives in a directory literally called `tests`, so every
#    `conftest.py` claims the module name `tests.conftest`. The second one
#    collected aborts the run with ImportPathMismatchError. `--import-mode=
#    importlib` does NOT help — it renames test modules, but pytest still
#    registers conftests by that derived name and fails with "Plugin already
#    registered under a different name". The directory cannot be made a package
#    either: the version segment (`1.0.0`) is not a valid Python identifier.
#
# 2. Node handlers are imported as bare `from handler import ...` because a
#    Lambda unpacks each node flat at /var/task. `sys.modules["handler"]` binds
#    to whichever node imported first, so sibling nodes in one process silently
#    test each other's code.
#
# One process per node is therefore the isolation boundary, not a workaround —
# the same conclusion, for the same reason, as scripts/ci/backend-domain-tests.sh.
#
# GATING
# ------
# Suites listed in KNOWN_FAILING still run and still print their failures, but do
# not fail the job. That list is a ceiling: it may shrink, never grow. A suite NOT
# on the list that starts failing fails the pipeline, and a suite ON the list that
# starts passing also fails it — so the list cannot quietly rot.
#
# Usage:
#   scripts/ci/node-suites.sh                       # shared checks + all nodes + images + agents
#   scripts/ci/node-suites.sh map-items identity-apply   # only these nodes
#   scripts/ci/node-suites.sh intent-router              # also matches an image id
#   scripts/ci/node-suites.sh interface-agent            # also matches an agent id
#
# Covers Python node suites (`<node>/<version>/tests`, run under pytest), TypeScript
# node suites (`<node>/<version>/src/*.test.mjs`, run under `node --test`), container
# image suites (`extensions/images/<image>/<version>/tests`), AND AgentCore runtime
# container suites (`extensions/agents/<agent>/<version>/tests`).
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=lib/parallel.sh
. "$REPO_ROOT/scripts/ci/lib/parallel.sh"

# Node handlers import the shared middleware as `node_middleware` /
# `medialake_node_core`, which at runtime come from an attached Lambda layer. The
# layer is a source directory here, so it has to be on PYTHONPATH — without it 9
# of the 77 suites fail collection on ModuleNotFoundError, which looks like
# broken nodes and is really a missing path.
export PYTHONPATH="$REPO_ROOT/layers/node-middleware-python/python${PYTHONPATH:+:$PYTHONPATH}"
# The serving images copy the shared bundle verifier beside their handlers;
# their suites import it the same way.
export PYTHONPATH="$REPO_ROOT/layers/model-serving/python:$PYTHONPATH"

# Run through backend's dev extra: extensions/nodes is not itself a uv project,
# and backend's dev extra is where the node suites' test dependencies are
# declared (pytest, hypothesis, and the image codec wheels the container nodes'
# decode tests need). Same choice `test:extensions` already made.
cd "$REPO_ROOT/backend"

# Suites with real, pre-existing failures, as `nodes/<node>/<version>` or
# `images/<image>/<version>`. Empty means every suite gates the build.
KNOWN_FAILING=()

# Per-suite wall-clock budget. Generous because it also covers cold interpreter
# start; the slowest real suite is well under a minute.
PER_SUITE_TIMEOUT="${PER_SUITE_TIMEOUT:-300}"

# Echo the part of a pytest run that says WHAT failed. `-rN` in backend's addopts
# suppresses the short summary and a blind tail lands in the warnings block, so
# the runs below pass `-rf` (last flag wins) and this prints from the summary
# header onward, falling back to a tail when there is none — a collection error
# or a timeout kill produces no summary.
print_failure_detail() {
    local output="$1"
    if printf '%s' "$output" | grep -q 'short test summary info'; then
        printf '%s\n' "$output" | sed -n '/short test summary info/,$p' | head -n 40
    else
        printf '%s\n' "$output" | tail -n 40
    fi
}

is_known_failing() {
    local needle="$1"
    # ${arr[@]+...} guards the empty-array case: under `set -u`, expanding an
    # empty array errors on bash < 4.4 (macOS ships 3.2).
    for s in ${KNOWN_FAILING[@]+"${KNOWN_FAILING[@]}"}; do
        [ "$s" = "$needle" ] && return 0
    done
    return 1
}

# `<node>/<version>` for every per-node suite, or only the requested nodes.
#
# Container-image suites (`extensions/images/<image>/<version>/tests`) are discovered the
# same way and reported with an `images/` prefix. They were in the same position the node
# suites were in before this script existed: 276 tests across three images that no job ran,
# holding the digest-verification and preprocessing-geometry checks for the ONNX inference
# path and the model-resolution checks for Demucs. They need the same one-process-per-suite
# isolation for the same reason — each image's conftest puts its own `src/` on sys.path, so
# two in one process shadow each other's modules.
discover_suites() {
    if [ "$#" -gt 0 ]; then
        local name
        for name in "$@"; do
            find "$REPO_ROOT/extensions/nodes/$name" -mindepth 2 -maxdepth 2 \
                -type d -name tests 2>/dev/null
            find "$REPO_ROOT/extensions/images/$name" -mindepth 2 -maxdepth 2 \
                -type d -name tests 2>/dev/null
        done
    else
        find "$REPO_ROOT/extensions/nodes" -mindepth 3 -maxdepth 3 -type d -name tests
        find "$REPO_ROOT/extensions/images" -mindepth 3 -maxdepth 3 -type d -name tests
    fi | sed "s|^$REPO_ROOT/extensions/nodes/|nodes/|; s|^$REPO_ROOT/extensions/images/|images/|; s|/tests$||" | sort
}

# --- one unit per suite, all kinds in one pool ---------------------------------------------------
# A unit is "<kind>:<path>". Each runs in its own process, as before; they now run concurrently,
# as many at once as the job has CPUs (CI_JOBS overrides; CI_JOBS=1 is the old serial order).

classify() {   # label status summary output
    local label="$1" status="$2" summary="$3" output="$4"
    [ -z "$summary" ] && summary="(no summary; exit ${status})"
    if [ "$status" -eq 0 ]; then
        if is_known_failing "$label"; then
            printf '%-34s NOW GREEN  %s\n' "$label" "$summary"; printf '@@result pass-unexpected %s\n' "$label"
        else
            printf '%-34s ok         %s\n' "$label" "$summary"
        fi
        return
    fi
    if is_known_failing "$label"; then
        printf '%-34s known-bad  %s\n' "$label" "$summary"; printf '@@result tolerated %s\n' "$label"
    else
        printf '%-34s FAILED     %s\n' "$label" "$summary"; printf '@@result fail %s\n' "$label"
        print_failure_detail "$output"
    fi
}

# "skipped" is in the summary so a suite whose tests skip (a lost dependency) shows a count.
pytest_summary() { printf '%s' "$1" | grep -oE '[0-9]+ (passed|failed|skipped)|[0-9]+ errors?|no tests ran' | tr '\n' ' '; }

run_unit() {
    local kind="${1%%:*}" path="${1#*:}" output status label suite_path
    case "$kind" in
        shared)
            output="$(timeout "$PER_SUITE_TIMEOUT" uv run --extra dev python -m pytest \
                ../extensions/nodes/tests -q -rf --no-cov 2>&1)"; status=$?
            # Keep the historical failure label for the shared cross-node checks.
            if [ "$status" -eq 0 ]; then printf '%-34s ok         %s\n' "shared" "$(pytest_summary "$output")"
            else printf '%-34s FAILED     %s\n' "shared" "$(pytest_summary "$output")"
                 printf '@@result fail extensions/nodes/tests\n'; print_failure_detail "$output"; fi ;;
        py|image|agent)
            case "$kind" in
                py) suite_path="../extensions/$path/tests"; label="$path" ;;
                image) suite_path="../extensions/images/$path/tests"; label="$path (image)" ;;
                agent) suite_path="../extensions/agents/$path/tests"; label="$path (agent)" ;;
            esac
            [ -d "$suite_path" ] || { printf '%-34s SKIP (no such suite)\n' "$label"; return; }
            output="$(timeout "$PER_SUITE_TIMEOUT" uv run --extra dev python -m pytest \
                "$suite_path" -q -rf --no-cov 2>&1)"; status=$?
            classify "$label" "$status" "$(pytest_summary "$output")" "$output" ;;
        js)
            local test_file="$path" src_dir suite summary
            src_dir="$(dirname "$test_file")"
            suite="$(printf '%s' "$src_dir" | sed "s|^$REPO_ROOT/extensions/nodes/||; s|/src$||")"
            label="$suite (js)"
            if [ -f "$src_dir/package.json" ] && [ ! -d "$src_dir/node_modules" ]; then
                if ! (cd "$src_dir" && npm ci --ignore-scripts --no-audit --no-fund >/dev/null 2>&1); then
                    printf '%-34s FAILED     (npm ci failed)\n' "$suite"; printf '@@result fail %s\n' "$label"; return
                fi
            fi
            output="$(cd "$src_dir" && timeout "$PER_SUITE_TIMEOUT" node --test "$(basename "$test_file")" 2>&1)"; status=$?
            summary="$(printf '%s' "$output" | grep -oE '^# (tests|pass|fail) [0-9]+' | tr '\n' ' ')"
            [ -z "$summary" ] && summary="$(printf '%s' "$output" | grep -oE 'ℹ (tests|pass|fail) [0-9]+' | tr '\n' ' ')"
            rm -f "$src_dir/handler.js"
            classify "$label" "$status" "$summary" "$output" ;;
    esac
}

discover_js_suites() {
    if [ "$#" -gt 0 ]; then
        local node
        for node in "$@"; do
            find "$REPO_ROOT/extensions/nodes/$node" -mindepth 3 -maxdepth 3 \
                -name '*.test.mjs' -not -path '*/node_modules/*' 2>/dev/null
        done
    else
        find "$REPO_ROOT/extensions/nodes" -mindepth 4 -maxdepth 4 \
            -name '*.test.mjs' -not -path '*/node_modules/*'
    fi | sort
}

discover_image_suites() {
    if [ "$#" -gt 0 ]; then
        local image
        for image in "$@"; do
            find "$REPO_ROOT/extensions/images/$image" -mindepth 2 -maxdepth 2 \
                -type d -name tests 2>/dev/null
        done
    else
        find "$REPO_ROOT/extensions/images" -mindepth 3 -maxdepth 3 -type d -name tests
    fi | sed "s|^$REPO_ROOT/extensions/images/||; s|/tests$||" | sort
}

discover_agent_suites() {
    if [ "$#" -gt 0 ]; then
        local agent
        for agent in "$@"; do
            find "$REPO_ROOT/extensions/agents/$agent" -mindepth 2 -maxdepth 2 \
                -type d -name tests 2>/dev/null
        done
    else
        find "$REPO_ROOT/extensions/agents" -mindepth 3 -maxdepth 3 -type d -name tests
    fi | while IFS= read -r candidate; do
        # A `tests` directory holding no test files is not a failing suite, it is
        # not a suite. Retired agent versions leave one behind: the tracked source
        # is deleted but local `__pycache__` / `.pytest_cache` keep the directory
        # on disk, so discovery finds a `tests` dir whose only contents are
        # gitignored bytecode. Reporting that as "no tests ran" turned a stale
        # local directory into a red build for everyone who had one.
        if find "$candidate" -maxdepth 1 -name 'test_*.py' -print -quit | grep -q .; then
            printf '%s\n' "$candidate"
        fi
    done | sed "s|^$REPO_ROOT/extensions/agents/||; s|/tests$||" | sort
}


declare -a units=()
[ "$#" -eq 0 ] && units+=("shared:")
while IFS= read -r s; do [ -n "$s" ] && units+=("py:$s"); done < <(discover_suites "$@")
while IFS= read -r s; do [ -n "$s" ] && units+=("js:$s"); done < <(discover_js_suites "$@")
while IFS= read -r s; do [ -n "$s" ] && units+=("image:$s"); done < <(discover_image_suites "$@")
while IFS= read -r s; do [ -n "$s" ] && units+=("agent:$s"); done < <(discover_agent_suites "$@")

jobs_n="$(ci_jobs 1024)"
printf '%s\n' "Running ${#units[@]} extension suite(s), one process each, ${jobs_n} at a time."
printf '%s\n' "-------------------------------------------------------------"
t_all=$SECONDS
run_pool run_unit "$jobs_n" "${units[@]}"
mapfile -t unexpected_failures < <(pool_collect fail)
mapfile -t unexpected_passes < <(pool_collect pass-unexpected)
mapfile -t tolerated < <(pool_collect tolerated)
printf '%s\n' "-------------------------------------------------------------"
printf 'Wall time: %ss for %s suite(s).\n' "$((SECONDS - t_all))" "${#units[@]}"

exit_code=0
[ "${#tolerated[@]}" -gt 0 ] && \
    printf 'Tolerated (known pre-existing failures): %s\n' "${tolerated[*]}"
if [ "${#unexpected_failures[@]}" -gt 0 ]; then
    printf 'FAIL: suite(s) that should be green are failing: %s\n' "${unexpected_failures[*]}"
    exit_code=1
fi
if [ "${#unexpected_passes[@]}" -gt 0 ]; then
    printf 'FAIL: suite(s) now pass and must be removed from KNOWN_FAILING in %s: %s\n' \
        "scripts/ci/node-suites.sh" "${unexpected_passes[*]}"
    exit_code=1
fi
[ "$exit_code" -eq 0 ] && printf 'All gated node suites are green.\n'
exit "$exit_code"
