#!/usr/bin/env bash
# Run ONLY the test suites affected by the current change.
#
# WHY THIS EXISTS
# ---------------
# Validation runs at three cadences and picking the wrong one wastes an hour:
#
#   Tier 0  per edit          `pnpm test:file` / `pnpm test:dir`      3-5s
#   Tier 1  per story/task    `make test-scope`  (this script)        seconds-1m
#   Tier 2  major boundary    `make test`                            ~10-15m
#
# Tier 2 is roughly 15 minutes (infra pytest ~4m + every layer suite + every
# pipeline-node suite + 6154 frontend tests ~2m10s + shared-node + contracts).
# It belongs at a MAJOR BOUNDARY — every story in the epic/phase done, a switch
# between codebases, a contract change, or immediately before a CR or deploy.
# Run it per story and the round trip is long enough that the loop stops
# happening and the agent starts guessing instead of measuring.
#
# Every per-suite runner in this repo already accepts a filter — this script is
# the missing piece that decides WHICH filter from what actually changed.
#
# WHY PATH FILTERS AND NOT `vitest related`
# -----------------------------------------
# `vitest related` walks the import graph, which sounds ideal and is not: on a
# widely-imported module it selects everything. Measured on this repo,
# `vitest related src/utils/logger.ts` ran 380 files / 6154 tests in 131s — the
# entire suite, because `logger` is imported nearly everywhere. So the default
# here is a PATH filter derived from the changed file's own directory, which is
# predictable and bounded. `--related` is available when you actually want the
# graph, and it warns when the selection blows up.
#
# WHAT IT DELIBERATELY DOES NOT DO
# --------------------------------
# It does not run the cross-cutting backend suites (`architecture`, `guardrails`,
# `properties`, `shared`) unless they themselves changed. Those exist to catch
# exactly the coupling a narrow run cannot see, so they belong to the Tier 2
# full run, not the edit loop. This script is a fast signal, not a substitute for
# the gate — see `--help`.
#
# Usage:
#   scripts/test-scope.sh                  # suites affected by uncommitted work
#   scripts/test-scope.sh --list           # print the plan, run nothing
#   scripts/test-scope.sh --since main     # affected by this branch vs main
#   scripts/test-scope.sh --paths a.ts b.py
#   scripts/test-scope.sh --lint           # also lint just the changed files
#   scripts/test-scope.sh --related        # frontend: use the import graph
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

LIST_ONLY=0
WITH_LINT=0
USE_RELATED=0
SINCE=""
declare -a EXPLICIT_PATHS=()

usage() {
    sed -n '2,/^set -uo/p' "$0" | sed 's/^# \{0,1\}//' | sed '$d'
    exit 0
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --list|-n)   LIST_ONLY=1; shift ;;
        --lint)      WITH_LINT=1; shift ;;
        --related)   USE_RELATED=1; shift ;;
        --since)     SINCE="${2:-}"; shift 2 ;;
        --paths)     shift; while [ "$#" -gt 0 ] && [[ "$1" != --* ]]; do EXPLICIT_PATHS+=("$1"); shift; done ;;
        --help|-h)   usage ;;
        *)           printf 'Unknown option: %s (try --help)\n' "$1" >&2; exit 2 ;;
    esac
done

# ---------------------------------------------------------------------------
# 1. What changed
# ---------------------------------------------------------------------------
declare -a CHANGED=()

collect_changed() {
    if [ "${#EXPLICIT_PATHS[@]}" -gt 0 ]; then
        CHANGED=("${EXPLICIT_PATHS[@]}")
        return
    fi
    local raw
    if [ -n "$SINCE" ]; then
        # Branch scope: the merge-base diff plus anything not yet committed, so a
        # run mid-change sees the work in progress rather than only what landed.
        raw="$(
            { git diff --name-only "$(git merge-base "$SINCE" HEAD)" HEAD
              git diff --name-only HEAD
              git diff --name-only --cached
              git ls-files --others --exclude-standard
            } 2>/dev/null
        )"
    else
        raw="$(
            { git diff --name-only HEAD
              git diff --name-only --cached
              git ls-files --others --exclude-standard
            } 2>/dev/null
        )"
    fi
    while IFS= read -r line; do
        [ -n "$line" ] && CHANGED+=("$line")
    done < <(printf '%s\n' "$raw" | sort -u)
}

collect_changed

if [ "${#CHANGED[@]}" -eq 0 ]; then
    printf 'No changed files detected — nothing to test.\n'
    printf 'Use --since <ref> for branch scope, or --paths <files> to force a selection.\n'
    exit 0
fi

# ---------------------------------------------------------------------------
# 2. Map changed paths -> the narrowest suite that covers them
# ---------------------------------------------------------------------------
# Each PLAN entry is `<label>|<shell command>`. Sets are kept as newline strings
# rather than associative arrays so this runs on the bash 3.2 that ships with
# macOS.
PLAN=""
NOTES=""
FE_FILTERS=""
FE_RELATED_FILES=""
FE_FULL=0
BE_DOMAINS=""
BE_CROSSCUTTING=""
LAYERS=""
NODES=""
AGENTS=""
INFRA=0
INFRA_PROVISIONER=0
CONTRACTS=0
SHARED_NODE=0
MODELS_TS=0
EXTENSIONS=0
TEMPLATES=0
AUTHORIZER=0
VISUAL=0
QA_SPECS=0
PY_LINT_FILES=""
TS_LINT_FILES=""

# Every plan line is `eval`ed, so each path or name in it must be shell-quoted.
# TanStack file routes carry a literal `$` (`assets/$assetId.tsx`): left bare it
# is expanded as a variable — an unbound-variable abort under `set -u`. Paths
# with spaces or glob characters split or expand the same way. `%q` is bash 3.2
# safe. $1=newline list (optional $2 prefix per item) -> space-separated words.
quote_words() {
    local item sep=""
    while IFS= read -r item; do
        [ -n "$item" ] || continue
        printf '%s%q' "$sep" "${2:-}$item"
        sep=" "
    done < <(printf '%s\n' "$1")
}

add_unique() { # $1=list  $2=item -> echoes the new list
    local list="$1" item="$2"
    if printf '%s\n' "$list" | grep -qxF "$item"; then printf '%s' "$list"
    else printf '%s\n%s' "$list" "$item" | sed '/^$/d'; fi
}

# Backend suites under backend/tests that are NOT a single domain's tests. A
# narrow run must not claim to have covered these.
is_crosscutting_backend() {
    case "$1" in architecture|guardrails|properties|shared) return 0 ;; *) return 1 ;; esac
}

for f in "${CHANGED[@]}"; do
    # ---- lint buckets (independent of test mapping) ----
    case "$f" in
        # Only the paths the ruff pre-commit hook and the CI lint job cover, so a scoped
        # run never reports findings the gate does not (or misses ones it does).
        *.py)          case "$f" in infra/*|backend/*|layers/shared-utilities/*) [ -e "$f" ] && PY_LINT_FILES="$(add_unique "$PY_LINT_FILES" "$f")" ;; esac ;;
        *.ts|*.tsx)    case "$f" in frontend/*) [ -e "$f" ] && TS_LINT_FILES="$(add_unique "$TS_LINT_FILES" "$f")" ;; esac ;;
    esac

    case "$f" in
        # ---------------- frontend ----------------
        frontend/vitest.config.ts|frontend/vite.config.ts|frontend/tsconfig*.json|frontend/package.json|frontend/tailwind.config.ts|frontend/src/test/setup.ts)
            FE_FULL=1
            NOTES="$(add_unique "$NOTES" "frontend config changed ($f) — the whole frontend suite is in scope, not a slice")"
            ;;
        frontend/src/features/*)
            feature="$(printf '%s' "$f" | cut -d/ -f4)"
            FE_FILTERS="$(add_unique "$FE_FILTERS" "src/features/$feature")"
            FE_RELATED_FILES="$(add_unique "$FE_RELATED_FILES" "${f#frontend/}")"
            ;;
        frontend/src/shared/*)
            sub="$(printf '%s' "$f" | cut -d/ -f4)"
            FE_FILTERS="$(add_unique "$FE_FILTERS" "src/shared/$sub")"
            FE_RELATED_FILES="$(add_unique "$FE_RELATED_FILES" "${f#frontend/}")"
            ;;
        frontend/src/routeTree.gen.ts)
            NOTES="$(add_unique "$NOTES" "routeTree.gen.ts is generated — never hand-edit it (AGENTS.md)")"
            ;;
        frontend/src/*/*)
            top="$(printf '%s' "$f" | cut -d/ -f3)"
            FE_FILTERS="$(add_unique "$FE_FILTERS" "src/$top")"
            FE_RELATED_FILES="$(add_unique "$FE_RELATED_FILES" "${f#frontend/}")"
            ;;
        frontend/src/*)
            # App shell (App.tsx, main.tsx, router.tsx, index.css) — no directory
            # to scope to, so fall back to the import graph.
            FE_RELATED_FILES="$(add_unique "$FE_RELATED_FILES" "${f#frontend/}")"
            USE_RELATED=1
            NOTES="$(add_unique "$NOTES" "app-shell file changed ($f) — using the import graph, which may select most of the suite")"
            ;;
        frontend/visual/*)
            VISUAL=1 ;;

        # ---------------- qa intent specs ----------------
        qa/specs/*|qa/run.py)
            QA_SPECS=1 ;;

        # ---------------- backend ----------------
        backend/src/auth/custom_authorizer/*)
            AUTHORIZER=1 ;;
        backend/src/shared-node/*)
            SHARED_NODE=1 ;;
        backend/src/models/*)
            MODELS_TS=1 ;;
        backend/src/_examples/*)
            NOTES="$(add_unique "$NOTES" "backend/src/_examples is reference-only and must not be copied from (AGENTS.md)")" ;;
        backend/src/*)
            d="$(printf '%s' "$f" | cut -d/ -f3)"
            [ -d "backend/tests/$d" ] && BE_DOMAINS="$(add_unique "$BE_DOMAINS" "$d")"
            ;;
        backend/tests/*)
            d="$(printf '%s' "$f" | cut -d/ -f3)"
            if is_crosscutting_backend "$d"; then BE_CROSSCUTTING="$(add_unique "$BE_CROSSCUTTING" "$d")"
            elif [ -d "backend/tests/$d" ]; then BE_DOMAINS="$(add_unique "$BE_DOMAINS" "$d")"; fi
            ;;

        # ---------------- layers ----------------
        # The permissions GRAMMAR lives in the layer but is consumed in four other
        # places, and a path-based mapper cannot see that. This bit me: the new
        # `identify` action was added to the layer's ACTIONS, every scoped suite was
        # green, and CI failed on `tests/permissions/test_get_registry.py` because
        # `GET /permissions/registry` projects those categories and had not been
        # updated. Nothing in that change lived under `backend/src/permissions/`, so
        # the permissions domain was never selected.
        #
        #   * backend `permissions` — projects ACTIONS/RESOURCES over the wire.
        #   * custom authorizer — keeps a DUAL COPY of permissions.py.
        #   * `guardrails` — holds the dual-copy sync test.
        #   * frontend `src/authorization` — mirrors the grammar (backendParity).
        layers/shared-utilities/python/shared_utilities/permissions.py|layers/shared-utilities/python/shared_utilities/system_permission_sets.py)
            LAYERS="$(add_unique "$LAYERS" "shared-utilities")"
            [ -d "backend/tests/permissions" ] && BE_DOMAINS="$(add_unique "$BE_DOMAINS" "permissions")"
            AUTHORIZER=1
            BE_CROSSCUTTING="$(add_unique "$BE_CROSSCUTTING" "guardrails")"
            FE_FILTERS="$(add_unique "$FE_FILTERS" "src/authorization")"
            NOTES="$(add_unique "$NOTES" "the permissions grammar changed — every catalogued action must also be PROJECTED by GET /permissions/registry (backend/src/permissions/api/routes/get_registry.py) or the authoring UI cannot offer it")"
            ;;
        layers/shared-utilities/*|layers/tests/*)
            LAYERS="$(add_unique "$LAYERS" "shared-utilities")" ;;
        layers/node-middleware-python/*)
            LAYERS="$(add_unique "$LAYERS" "node-middleware-python")" ;;
        layers/node-middleware-js/*)
            LAYERS="$(add_unique "$LAYERS" "node-middleware-js")" ;;
        layers/scripts/*|layers/buildspecs/*)
            NOTES="$(add_unique "$NOTES" "layer build tooling changed — a layer rebuild may be required before deploy (AGENTS.md: layers, then synth, then deploy)")" ;;

        # ---------------- pipeline nodes / extensions ----------------
        extensions/nodes/*)
            NODES="$(add_unique "$NODES" "$(printf '%s' "$f" | cut -d/ -f3)")" ;;
        # AgentCore runtime containers. Routed to the same runner as nodes and
        # images (node-suites.sh matches an agent id too), so an agent edit gets a
        # real scoped suite instead of the "no scoped suite exists" note it used
        # to fall through to.
        extensions/agents/*)
            AGENTS="$(add_unique "$AGENTS" "$(printf '%s' "$f" | cut -d/ -f3)")" ;;
        extensions/templates/*)
            # A template IS gated, contrary to the blanket `extensions/*` note below: the
            # handle cross-check refuses an edge naming a handle its pinned node version does
            # not declare, and the catalog suites validate the manifest and the seeder bundle.
            # Those are cheap and they are the difference between "the template file parses"
            # and "the template can be installed at all" — a template that fails them is
            # published as available and then fails every import with PIPE_011.
            #
            # The templates and pipelines backend domains also read the SHIPPED library: the
            # variable-lint census counts every version's display-name channel, and the
            # pipelines suites pin the newest version of each lineage. A new template version
            # moves both, and neither ran here until a full run caught it (person-identity
            # 1.3.1: the census went 201 -> 202 with no scoped suite noticing).
            TEMPLATES=1
            for d in templates pipelines; do
                [ -d "backend/tests/$d" ] && BE_DOMAINS="$(add_unique "$BE_DOMAINS" "$d")"
            done ;;
        extensions/*)
            EXTENSIONS=1 ;;

        # ---------------- infra ----------------
        infra/constructs/data/opensearch/provisioner/*)
            INFRA_PROVISIONER=1 ;;
        infra/*)
            INFRA=1 ;;

        # ---------------- contracts ----------------
        contracts/*)
            CONTRACTS=1 ;;
    esac
done

# ---------------------------------------------------------------------------
# 3. Build the plan
# ---------------------------------------------------------------------------
if [ "$FE_FULL" -eq 1 ]; then
    PLAN="$(add_unique "$PLAN" "frontend (FULL suite, ~2m10s)|cd frontend && pnpm run test:run")"
elif [ "$USE_RELATED" -eq 1 ] && [ -n "$FE_RELATED_FILES" ]; then
    files="$(quote_words "$FE_RELATED_FILES")"
    PLAN="$(add_unique "$PLAN" "frontend (import graph — may select the whole suite, ~2m)|cd frontend && pnpm exec vitest related --run --config vitest.config.ts $files")"
elif [ -n "$FE_FILTERS" ]; then
    filters="$(quote_words "$FE_FILTERS")"
    nfilters="$(printf '%s\n' "$FE_FILTERS" | grep -c .)"
    PLAN="$(add_unique "$PLAN" "frontend ($nfilters path filter/s, ~seconds)|cd frontend && pnpm exec vitest run --config vitest.config.ts --maxWorkers=35% $filters")"
fi

if [ -n "$BE_DOMAINS" ]; then
    doms="$(quote_words "$BE_DOMAINS")"
    PLAN="$(add_unique "$PLAN" "backend domains: $doms (~25s each)|./scripts/ci/backend-domain-tests.sh $doms")"
    NOTES="$(add_unique "$NOTES" "cross-cutting backend suites (architecture, guardrails, properties, shared) are NOT in this run — they gate at the next major boundary")"
fi
if [ -n "$BE_CROSSCUTTING" ]; then
    doms="$(quote_words "$BE_CROSSCUTTING")"
    PLAN="$(add_unique "$PLAN" "backend cross-cutting: $doms (~25s each)|./scripts/ci/backend-domain-tests.sh $doms")"
fi
[ "$AUTHORIZER" -eq 1 ] && PLAN="$(add_unique "$PLAN" "custom authorizer|cd backend/src/auth/custom_authorizer && uv run --extra dev python -m pytest tests/ -q --no-cov")"
[ "$SHARED_NODE" -eq 1 ] && PLAN="$(add_unique "$PLAN" "shared-node|cd backend/src/shared-node && pnpm test")"
[ "$MODELS_TS" -eq 1 ] && PLAN="$(add_unique "$PLAN" "models (TS)|cd backend/src/models && pnpm test")"

if [ -n "$LAYERS" ]; then
    while IFS= read -r l; do
        [ -n "$l" ] && PLAN="$(add_unique "$PLAN" "layer: $l (~30s-2m)|./scripts/ci/layer-tests.sh $(quote_words "$l")")"
    done < <(printf '%s\n' "$LAYERS")
fi
if [ -n "$NODES" ]; then
    ns="$(quote_words "$NODES")"
    PLAN="$(add_unique "$PLAN" "pipeline nodes: $ns (~60s)|./scripts/ci/node-suites.sh $ns")"
fi
if [ -n "$AGENTS" ]; then
    as="$(quote_words "$AGENTS")"
    PLAN="$(add_unique "$PLAN" "agent runtimes: $as (~5s)|./scripts/ci/node-suites.sh $as")"
    NOTES="$(add_unique "$NOTES" "agent container changed — its suite stubs strands/ag-ui-strands, so a library contract change is NOT covered; drive one live turn before deploy")"
fi

[ "$INFRA_PROVISIONER" -eq 1 ] && PLAN="$(add_unique "$PLAN" "infra: opensearch provisioner (~30s)|cd infra && uv run --extra dev python -m pytest constructs/data/opensearch/provisioner/tests -q")"
if [ "$INFRA" -eq 1 ]; then
    if [ -n "${INFRA_K:-}" ]; then
        PLAN="$(add_unique "$PLAN" "infra (-k '$INFRA_K')|cd infra && uv run --extra dev python -m pytest tests/ -q -k '$INFRA_K'")"
        NOTES="$(add_unique "$NOTES" "INFRA_K narrowed the infra suite — an empty selection exits 5 and proves nothing; drop INFRA_K to run it whole")"
    else
        PLAN="$(add_unique "$PLAN" "infra (FULL tests/, ~4m — the most expensive suite)|cd infra && uv run --extra dev python -m pytest tests/ -q")"
        NOTES="$(add_unique "$NOTES" "infra/tests is one suite and is not path-scoped here; set INFRA_K='<expr>' to narrow deliberately")"
    fi
    NOTES="$(add_unique "$NOTES" "infra changed — run 'make synth' before any deploy (AGENTS.md)")"
fi
[ "$CONTRACTS" -eq 1 ] && PLAN="$(add_unique "$PLAN" "contracts conformance|bash contracts/scripts/validate-consumers.sh")"
[ "$EXTENSIONS" -eq 1 ] && NOTES="$(add_unique "$NOTES" "extensions/ changed outside nodes/ — no scoped suite exists; the CI test:extensions job covers it")"
if [ "$TEMPLATES" -eq 1 ]; then
    # `-n 0` on purpose. These suites synth the template seeder, which bundles the catalog into
    # ONE fixed in-repo path under a cross-process lock; `infra/pyproject.toml` runs `-n auto`,
    # and the workers contending on that lock hung this selection past 20 minutes twice. Serial
    # it is 17s for the handle gate.
    PLAN="$(add_unique "$PLAN" "template handles + catalog (~30s)|cd infra && uv run --extra dev python -m pytest tests/test_pipeline_template_handles.py tests/stacks/test_templates_service_stack.py -q -n 0")"
    NOTES="$(add_unique "$NOTES" "a template version is IMMUTABLE once published — the seeder never overwrites one, so a fix is a new version directory, and publishing runs in PipelineHydrationStack (not TemplatesServiceStack)")"
fi
[ "$VISUAL" -eq 1 ] && PLAN="$(add_unique "$PLAN" "visual regression (~4m, needs baselines + a target)|cd frontend && pnpm run test:visual")"
# Static lint only: no target, no browser, no cost. The agent-executed pass is
# a separate deliberate act (make qa-plan), never something a scoped run starts.
[ "$QA_SPECS" -eq 1 ] && PLAN="$(add_unique "$PLAN" "qa spec lint (~1s)|python3 qa/run.py validate")"

if [ "$WITH_LINT" -eq 1 ]; then
    if [ -n "$NODES" ] || [ -n "$AGENTS" ] || [ "$EXTENSIONS" -eq 1 ]; then
        PLAN="$(add_unique "$PLAN" "extensions contract lint (~10s)|cd backend && uv run --extra dev python ../scripts/lint-extensions.py")"
    fi
    if [ -n "$PY_LINT_FILES" ]; then
        pyf="$(quote_words "$PY_LINT_FILES" "$REPO_ROOT/")"
        # Through infra's pinned ruff on purpose: a PATH ruff answers a different
        # question than CI's (AGENTS.md).
        PLAN="$(add_unique "$PLAN" "ruff check (changed)|cd infra && uv run --extra dev ruff check $pyf")"
        PLAN="$(add_unique "$PLAN" "ruff format --check (changed)|cd infra && uv run --extra dev ruff format --check $pyf")"
    fi
    if [ -n "$TS_LINT_FILES" ]; then
        tsf="$(quote_words "$(printf '%s' "$TS_LINT_FILES" | sed 's|^frontend/||')")"
        PLAN="$(add_unique "$PLAN" "eslint (changed)|cd frontend && pnpm exec eslint --cache $tsf")"
    fi
fi

PLAN="$(printf '%s\n' "$PLAN" | sed '/^$/d')"

# ---------------------------------------------------------------------------
# 4. Report and run
# ---------------------------------------------------------------------------
printf '%s\n' "============================================================="
printf 'Scoped test plan — %s changed file(s)%s\n' "${#CHANGED[@]}" "$([ -n "$SINCE" ] && printf ' vs %s' "$SINCE")"
printf '%s\n' "============================================================="

if [ -z "$PLAN" ]; then
    printf 'No test suite maps to these changes:\n'
    printf '  %s\n' "${CHANGED[@]}"
    printf '\nIf that is wrong, the mapping in scripts/test-scope.sh needs a case for it.\n'
    exit 0
fi

n=0
while IFS= read -r entry; do
    n=$((n + 1))
    printf '  %d. %s\n' "$n" "${entry%%|*}"
    printf '       %s\n' "${entry#*|}"
done < <(printf '%s\n' "$PLAN")

if [ -n "$NOTES" ]; then
    printf '\nNotes:\n'
    while IFS= read -r note; do
        [ -n "$note" ] && printf '  - %s\n' "$note"
    done < <(printf '%s\n' "$NOTES")
fi

printf '\nTier 1 (scoped). The full ~15m gate (`make test`) belongs at a MAJOR BOUNDARY\nonly — epic/phase complete, codebase switch, contract change, or pre-CR/deploy.\n'

if [ "$LIST_ONLY" -eq 1 ]; then
    printf '\n(--list: nothing executed)\n'
    exit 0
fi

printf '%s\n\n' "-------------------------------------------------------------"

declare -a failed=()
while IFS= read -r entry; do
    label="${entry%%|*}"
    cmd="${entry#*|}"
    printf '>>> %s\n' "$label"
    if ( eval "$cmd" ); then
        printf '<<< %s: ok\n\n' "$label"
    else
        printf '<<< %s: FAILED\n\n' "$label"
        failed+=("$label")
    fi
done < <(printf '%s\n' "$PLAN")

printf '%s\n' "============================================================="
if [ "${#failed[@]}" -gt 0 ]; then
    printf 'FAILED: %s\n' "${failed[*]}"
    exit 1
fi
printf 'Scoped suites passed. That is evidence about your slice, not the repo — the\ncross-cutting backend suites are excluded. Run `make test` at the next major boundary.\n'
