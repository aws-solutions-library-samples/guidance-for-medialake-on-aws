#!/usr/bin/env bash
# Run the Lambda-layer test suites.
#
# WHY THIS EXISTS
# ---------------
# `layers/` holds layer suites that `make test` does not run:
#
#   layers/tests                          — cross-layer packaging and data-boundary checks
#   layers/shared-utilities/tests         — the shared-utilities package tests
#   layers/node-middleware-python/tests   — the node middleware every pipeline
#                                           node runs inside
#   layers/node-middleware-js/...          — the JS/TS peer of that middleware
#   layers/neptune-client/tests,
#   layers/opensearch-client/tests        — client layers, each in its own env
#
# The cost of that was not hypothetical. `layers/tests/test_defense_in_depth.py`
# called `SearchIndex.from_dynamo_item`, a classmethod that exists nowhere in the
# repo, so its one property covering the real model raised AttributeError on the
# first example and had never verified anything — in the file whose subject is
# tenant key leakage. Nothing reported it because nothing ran it.
#
# WHY THE JS LAYER IS HERE
# ------------------------
# `layers/node-middleware-js` had 301 node:test tests and NOTHING ran them — no
# Makefile target, no CI job, no script referenced it. That is why its
# AssetAccessor still spoke a resolve contract the Asset Service had stopped
# serving, and why its `{{prev.*}}` resolver kept resolving a reference the Python
# peer had started refusing. `runtime_parity.test.mjs` exists precisely to catch
# that drift and it was never executed.
#
# It runs under `node --experimental-strip-types` (Node 24 strips TS types at
# load, so the layer ships .ts with no build step) rather than pytest, so it gets
# its own branch below instead of a SUITES entry.
#
# WHY TWO PROCESSES
# -----------------
# Each suite needs a different layer source on PYTHONPATH, and both layers ship
# top-level modules, so importing one does not help the other and running them
# together only risks the same sys.modules contention the node suites have. They
# are cheap (~10s and ~110s), so a process each costs nothing worth optimising.
#
# Usage:
#   scripts/ci/layer-tests.sh                     # all three
#   scripts/ci/layer-tests.sh shared-utilities    # one, by layer name
#   scripts/ci/layer-tests.sh node-middleware-js  # the JS layer only
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=lib/parallel.sh
. "$REPO_ROOT/scripts/ci/lib/parallel.sh"
# Suites run one after another (one dominates), each across all CPUs with pytest-xdist:
# node-middleware-python measured 232 s serial, 86 s with -n 8. XDIST_WORKERS overrides (0 = serial).
XDIST_WORKERS="${XDIST_WORKERS:-$(ci_cpus)}"

# Run through backend's dev extra: layers/ is not a uv project of its own, and
# backend's dev extra carries the pytest/hypothesis/moto these suites need. Same
# choice scripts/ci/node-suites.sh and the test:extensions job make.
cd "$REPO_ROOT/backend"

# `<name>|<space-separated test dirs>|<PYTHONPATH entry>`
SUITES=(
    "shared-utilities|layers/tests layers/shared-utilities/tests|layers/shared-utilities/python"
    "node-middleware-python|layers/node-middleware-python/tests|layers/node-middleware-python/python"
    # The buildspec/change-detection suites. Added because nothing ran them: three
    # assertions had gone stale against deliberate changes (the Node 22 -> 24 bump, and the
    # base-image pass becoming platform-aware for an x86 serving image) and nobody found
    # out. They guard the build logic that decides whether a node is rebuilt and what
    # architecture an image is built for — both failures that are invisible until a
    # deploy times out or a container will not start.
    "build-config|layers/build_config/tests|layers/build_config"
    "model-serving|layers/model-serving/tests|layers/model-serving/python"
    # The staging script and the pure Hub vetting rules the staging build and CI share
    # (runtime-models-huggingface). Nothing ran these before task 5.2.
    "model-runtime-scripts|scripts/model_runtime/tests|scripts/model_runtime"
    # The visual-corpus seeder's request building. A rebound variable made it send an
    # empty storageLocation and the nightly's corpus silently never seeded.
    "visual-corpus-scripts|scripts/tests|scripts"
    # Client layers with their own pyproject (pytest-asyncio, opensearch-py, respx are
    # not in backend's dev extra). A fourth field names that project: the suite runs in
    # the layer's own env, with its dev extra, instead of backend's. Nothing ran these
    # before; in backend's env 15 neptune and 10 opensearch tests fail on missing deps.
    "neptune-client|layers/neptune-client/tests|layers/neptune-client/python|layers/neptune-client"
    # DEPRECATED layer, still deployed for non-migrated services (see its pyproject).
    # Drop this line when the layer is retired.
    "opensearch-client|layers/opensearch-client/tests|layers/opensearch-client/python|layers/opensearch-client"
)

PER_SUITE_TIMEOUT="${PER_SUITE_TIMEOUT:-600}"

print_failure_detail() {
    local output="$1"
    if printf '%s' "$output" | grep -q 'short test summary info'; then
        printf '%s\n' "$output" | sed -n '/short test summary info/,$p' | head -n 40
    else
        printf '%s\n' "$output" | tail -n 40
    fi
}

declare -a failures=()

# In CI, a missing moto or hypothesis is an error, not a skip (the suites import both;
# a lost dev dependency must not turn into quiet skips). Locally the tests decide.
if [ -n "${CI:-}" ] && ! uv run --extra dev python -c 'import moto, hypothesis' >/dev/null 2>&1; then
    printf 'FAIL: moto or hypothesis is not importable in the backend dev env, and CI is set.\n'
    uv run --extra dev python -c 'import moto, hypothesis' 2>&1 | tail -n 3
    exit 1
fi

printf '%s\n' "Running ${#SUITES[@]} layer suite(s), one process each, xdist -n ${XDIST_WORKERS}."
printf '%s\n' "-------------------------------------------------------------"

for entry in "${SUITES[@]}"; do
    name="${entry%%|*}"
    rest="${entry#*|}"
    tests_spec="${rest%%|*}"
    rest="${rest#*|}"
    path_entry="${rest%%|*}"
    own_project=""
    [ "$rest" != "$path_entry" ] && own_project="${rest#*|}"

    if [ -n "${1:-}" ] && [ "$1" != "$name" ]; then
        continue
    fi

    read -r -a test_dirs <<< "$tests_spec"
    pytest_args=()
    missing_dir=""
    for test_dir in "${test_dirs[@]}"; do
        if [ ! -d "$REPO_ROOT/$test_dir" ]; then
            missing_dir="$test_dir"
            break
        fi
        pytest_args+=("../$test_dir")
    done
    if [ -n "$missing_dir" ]; then
        printf '%-26s SKIP (no such directory: %s)\n' "$name" "$missing_dir"
        continue
    fi

    uv_args=(--extra dev)
    # Own-project suites: that layer's dev extra, plus xdist (it is not in their extras).
    [ -n "$own_project" ] && uv_args=(--project "$REPO_ROOT/$own_project" --extra dev --with pytest-xdist)
    output="$(PYTHONPATH="$REPO_ROOT/$path_entry" timeout "$PER_SUITE_TIMEOUT" \
        uv run "${uv_args[@]}" python -m pytest "${pytest_args[@]}" -q -rfs --no-cov -n "$XDIST_WORKERS" 2>&1)"
    status=$?
    summary="$(printf '%s' "$output" \
        | grep -oE '[0-9]+ (passed|failed|skipped)|[0-9]+ errors?|no tests ran' | tr '\n' ' ')"
    [ -z "$summary" ] && summary="(no pytest summary; exit ${status})"

    if [ "$status" -eq 0 ]; then
        printf '%-26s ok         %s\n' "$name" "$summary"
        # Show why each test skipped (-rs), so a lost dependency is visible in the log.
        printf '%s\n' "$output" | grep -E '^SKIPPED ' | head -n 40
    else
        printf '%-26s FAILED     %s\n' "$name" "$summary"
        failures+=("$name")
        print_failure_detail "$output"
    fi
done

# ---------------------------------------------------------------------------
# The JS/TS middleware layer — node:test, not pytest.
# ---------------------------------------------------------------------------
JS_LAYER_DIR="$REPO_ROOT/layers/node-middleware-js/nodejs/node_middleware"
if { [ -z "${1:-}" ] || [ "$1" = "node-middleware-js" ]; } && [ -d "$JS_LAYER_DIR" ]; then
    if ! command -v node >/dev/null 2>&1; then
        printf '%-26s SKIP (node not installed)\n' "node-middleware-js"
    else
        # The JS suite checks JS against the Python layer (address policy parity).
        # Give it the same interpreter the Python suites use, which has the layer's
        # dependencies, and make a Python that cannot run the check fail the suite
        # instead of skipping it silently.
        parity_python="$(uv run --extra dev python -c 'import sys; print(sys.executable)' 2>/dev/null)"
        output="$(cd "$JS_LAYER_DIR" && MEDIALAKE_PARITY_PYTHON="$parity_python" \
            MEDIALAKE_PARITY_REQUIRED=1 timeout "$PER_SUITE_TIMEOUT" \
            node --experimental-strip-types --test ./*.test.mjs 2>&1)"
        status=$?
        summary="$(printf '%s' "$output" \
            | grep -oE '^. (tests|pass|fail) [0-9]+' | tr '\n' ' ')"
        [ -z "$summary" ] && summary="(no node:test summary; exit ${status})"

        if [ "$status" -eq 0 ]; then
            printf '%-26s ok         %s\n' "node-middleware-js" "$summary"
        else
            printf '%-26s FAILED     %s\n' "node-middleware-js" "$summary"
            failures+=("node-middleware-js")
            printf '%s\n' "$output" | grep -E '^.\s+(✖|not ok)|AssertionError' | head -n 40
        fi
    fi
fi

printf '%s\n' "-------------------------------------------------------------"

if [ "${#failures[@]}" -gt 0 ]; then
    printf 'FAIL: layer suite(s) failing: %s\n' "${failures[*]}"
    exit 1
fi

printf 'All layer suites are green.\n'
