#!/usr/bin/env bash
# Run backend/tests one domain at a time, in a separate pytest process each.
#
# WHY PER DOMAIN, NOT `pytest tests`
# ---------------------------------
# The backend Lambdas import their siblings flat (`from domain.models import`,
# `from config import`, `from repository import`) because Lambda unpacks each
# function at /var/task with no package nesting. Many domains therefore claim the
# SAME top-level module names, and whichever suite imports one first binds it in
# `sys.modules` for the rest of the process — so sibling domains silently resolve
# against the wrong code.
#
# The cost of ignoring that is large and misleading: `pytest tests` reports
# roughly 1085 failures and 1003 errors, while running the same suites one domain
# per process leaves about 109 failures and 6 errors. Around 90% of the "failing"
# backend suite is cross-domain import contention, not broken code. One process
# per domain is what makes the other ~9,000 tests meaningful.
#
# GATING
# ------
# Domains listed in KNOWN_FAILING still run and still print their failures, but
# do not fail the job. That list is a ceiling: it may shrink, never grow. A domain
# NOT on the list that starts failing fails the pipeline, and a domain ON the list
# that starts passing also fails it — so the list cannot quietly rot.
#
# SHARDING
# --------
# One runner needs ~30 minutes for every suite, so CI runs this script as N parallel
# jobs, each given `--shard I/N`. Every suite ("unit": a backend/tests domain, or one of
# the three own-package suites below) is assigned to exactly one shard by weight
# (UNIT_WEIGHTS: measured seconds per suite), largest first onto the lightest shard, so no
# shard gets two giants. The assignment is deterministic and depends only on the set of
# units, so the shards together always cover every suite exactly once; a new domain is
# picked up automatically at DEFAULT_WEIGHT. Each unit still runs in its own process.
# `--list [--shard I/N]` prints the units without running them.
#
# Usage:
#   scripts/ci/backend-domain-tests.sh                # every suite
#   scripts/ci/backend-domain-tests.sh assets me      # only these (domains or own-package suites)
#   scripts/ci/backend-domain-tests.sh --shard 2/4    # shard 2 of 4
#   scripts/ci/backend-domain-tests.sh --list --shard 2/4
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# shellcheck source=lib/parallel.sh
. "$REPO_ROOT/scripts/ci/lib/parallel.sh"
cd "$REPO_ROOT/backend"

# Domains with real, pre-existing failures. The list is EMPTY: every backend domain
# gates the build (since 2026-08-14). The gate is pass/fail per domain.
#
# History, for context only. On 2026-08-13, the first CI run where this job could
# execute tests (before that it had no `uv`, then an empty AWS_DEFAULT_REGION), the
# list held architecture, audit, config, guardrails, integrations, models and
# properties. None of them fails today; the notes below say how some came off.
#
# `nodes` and `pipelines` came OFF the list on 2026-08-13: both are green. This job
# refuses to let the list rot, so it failed until they were removed. Each had been
# recorded at 1 failure, and that single failure was the missing-region artifact
# above rather than a defect in the domain.
#
# `entities` came off too. On main it was recorded as "exceeds a 15m per-domain
# budget (never completed)", but the cause was not slowness: a collection-time
# ImportError under `-n auto`. `entities` imports the neptune-client layer, which
# imports httpx, which was not declared in the backend dev extras. With httpx
# declared it runs green in ~40s.
#
# `guardrails` came off on 2026-08-14: registry drift fixed by registering the
# agents/skills/integrations.sfntargets capabilities (per the guardrail's own
# register-the-data doctrine), intentional cross-tenant sweeps allowlisted with
# rationale, the permissions-vs-pipelines bare-`domain` import collision resolved
# with file-path loaders, and the Cedar policy count updated for the two
# additive permits.
#
# `config` came off on 2026-08-14: the satellite routes were fixed to read the
# snake_case dicts the repository actually returns (attribute access 500'd every
# satellite health/sync/decommission request), the schema-gateway test caught up
# with the PLATFORM_API_BASE_URL migration, seeds/assertions caught up with the
# snake_case storage shape, and the forwarding-rule/CF-template tests caught up
# with the no-InputTransformer + AllowAll-boundary + optional-bucket redesigns.
#
# `integrations` came off on 2026-08-14 — the LAST tolerated domain; the list is
# now EMPTY and every backend domain gates the build. Fixes: credential masking
# restored to the fixed-shape contract (Reqs 10.3/10.4 — the shared
# length-preserving mask leaked key length and could echo a 1-char secret
# back verbatim), test_workers' phantom `backend.src.*` imports corrected to the
# Lambda-flat `integrations.*` form + module-level env provided, SecretsGateway
# private-attr rename caught up, and BaseRequest's str_strip_whitespace
# reflected in the name-validation property.
KNOWN_FAILING=()

# Per-domain wall-clock budget.
PER_DOMAIN_TIMEOUT="${PER_DOMAIN_TIMEOUT:-900}"

# Echo the part of a pytest run that says WHAT failed.
#
# `-rN` in backend/pyproject.toml's addopts suppresses the short test summary, and
# a blind `tail` lands in pytest's warnings block — which on this suite is hundreds
# of lines of Powertools deprecation notices. The net effect was a gated job that
# could not tell you which test failed: diagnosing one flaky `pipelines` test meant
# re-running the whole domain locally.
#
# So the runs below pass `-rf` (last flag wins, overriding `-rN`) and this prints
# from the summary header onward, falling back to a tail when there is no summary at
# all — a collection error or a timeout kill produces none.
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
    for d in ${KNOWN_FAILING[@]+"${KNOWN_FAILING[@]}"}; do
        [ "$d" = "$needle" ] && return 0
    done
    return 1
}

# Suites that live in their own package under backend/src rather than backend/tests.
EXTRA_UNITS=(custom_authorizer websocket_transport notifications)

# Relative cost per unit: wall-clock seconds of each suite as this script printed them
# ("(Ns)") in the main pipeline's verify:backend 1/2 and 2/2 jobs of 2026-12-17
# (jobs 37653256 and 37653257). Suites run side by side there, so each number is time
# under a shared runner, not alone; that is the cost a shard actually pays. It includes
# the ~10 s a fresh `uv run` + pytest collection costs. Test counts are a poor guide:
# `guardrails` and `templates` take about as long with very different counts.
# Refresh from the per-suite "(Ns)" this script prints. A unit missing here gets
# DEFAULT_WEIGHT.
declare -A UNIT_WEIGHTS=(
    [guardrails]=314 [assets]=284 [templates]=270 [entities]=256 [pipelines]=219
    [connectors]=217 [collections]=176 [config]=162 [permissions]=145 [auth]=128
    [schema]=123 [models]=123 [notifications]=122 [prompts]=113 [search]=105 [agents]=90
    [me]=73 [custom_authorizer]=68 [websocket_transport]=67 [webhooks]=58 [indexes]=56
    [reviews]=52 [nodes]=45 [integrations]=45 [properties]=43 [tenants]=40
    [platform_ops]=34 [architecture]=32 [teams]=27 [audit]=26 [users]=23 [dashboard]=18
    [media]=17 [uploads]=15 [mcp_oauth_front]=14 [deprovision]=11 [diarization]=7
    [shared_utilities]=6 [shared]=4
)
DEFAULT_WEIGHT=60

list_all_units() {
    find tests -mindepth 1 -maxdepth 1 -type d \
        -not -name '__pycache__' -not -name '.*' -not -name '_*' \
        -exec basename {} \; | sort
    printf '%s\n' "${EXTRA_UNITS[@]}"
}

# Print the units of shard $1 of $2: heaviest first onto the currently lightest shard
# (ties broken by name), so the result is the same on every machine.
units_for_shard() {
    local idx="$1" total="$2" u
    for u in $(list_all_units); do
        printf '%s %s\n' "${UNIT_WEIGHTS[$u]:-$DEFAULT_WEIGHT}" "$u"
    done | sort -k1,1nr -k2,2 | awk -v idx="$idx" -v total="$total" '
        { best = 1
          for (i = 2; i <= total; i++) if (load[i] < load[best]) best = i
          load[best] += $1
          if (best == idx) print $2 }' | sort
}

shard=""; list_only=0; explicit=()
while [ "$#" -gt 0 ]; do
    case "$1" in
        --shard) shard="${2:-}"; shift 2 ;;
        --shard=*) shard="${1#--shard=}"; shift ;;
        --list) list_only=1; shift ;;
        *) explicit+=("$1"); shift ;;
    esac
done

if [ -n "$shard" ]; then
    case "$shard" in
        [1-9]*/[1-9]*) ;;
        *) printf 'bad --shard %s (want I/N, e.g. 2/4)\n' "$shard" >&2; exit 2 ;;
    esac
    shard_idx="${shard%/*}"; shard_total="${shard#*/}"
    if [ "$shard_idx" -gt "$shard_total" ]; then
        printf 'bad --shard %s: index is past the total\n' "$shard" >&2; exit 2
    fi
    mapfile -t units < <(units_for_shard "$shard_idx" "$shard_total")
elif [ "${#explicit[@]}" -gt 0 ]; then
    units=("${explicit[@]}")
else
    mapfile -t units < <(list_all_units)
fi

if [ "$list_only" -eq 1 ]; then
    printf '%s\n' "${units[@]}"
    exit 0
fi

declare -a unexpected_failures=()
declare -a unexpected_passes=()
declare -a tolerated=()
# Suites run concurrently, one process each, as many at once as the job has CPUs (CI_JOBS overrides;
# CI_JOBS=1 is the old one-after-another behaviour). Each pytest process needs roughly 1 GiB.
# CPUs are shared between concurrent domains and xdist workers inside each one. Domains already
# parallelise internally (backend addopts: -n auto), so leaving both at "all CPUs" would start
# CPUs x CPUs workers. Measured on 8 CPUs over all 39 suites: 4 domains x 2 workers 364 s,
# 4 x 4 373 s, 3 x 3 391 s, 8 x 0 442 s, 2 x 4 502 s. Default: CPUs/2 domains, 2 workers each.
# CI_JOBS and XDIST_WORKERS override (XDIST_WORKERS 0 or 1 = in-process).
cpus="$(ci_cpus)"
default_jobs=$(( cpus / 2 )); [ "$default_jobs" -ge 1 ] || default_jobs=1
jobs_n="$(CI_JOBS="${CI_JOBS:-$default_jobs}" ci_jobs 1536)"
# Workers per domain follow its weight: a domain carrying 40% of the shard's measured time gets 40% of
# the CPUs (at least 2, at most half), so the heaviest one is not left as the last process running on
# two workers while the others have finished. CI showed exactly that: templates ran 599 s on -n 2.
total_weight=0
for u in "${units[@]}"; do total_weight=$(( total_weight + ${UNIT_WEIGHTS[$u]:-$DEFAULT_WEIGHT} )); done
[ "$total_weight" -gt 0 ] || total_weight=1
workers_for() {   # domain -> xdist worker count (XDIST_WORKERS overrides; 0/1 = in process)
    local w
    if [ -n "${XDIST_WORKERS:-}" ]; then w="$XDIST_WORKERS"
    else
        w=$(( (cpus * ${UNIT_WEIGHTS[$1]:-$DEFAULT_WEIGHT} + total_weight / 2) / total_weight ))
        [ "$w" -lt 2 ] && w=2
        [ "$w" -gt $(( cpus / 2 )) ] && w=$(( cpus / 2 ))
    fi
    [ "$w" -ge 2 ] || w=0
    printf '%s\n' "$w"
}
xdist_workers="2-$(( cpus / 2 )) (by weight)"; [ -n "${XDIST_WORKERS:-}" ] && xdist_workers="$XDIST_WORKERS"
printf '%s\n' "Running ${#units[@]} backend suite(s), one process each, ${jobs_n} at a time, xdist -n ${xdist_workers} each, on ${cpus} CPU(s)${shard:+ (shard $shard)}."
printf '%s\n' "-------------------------------------------------------------"
# Run one backend/tests domain in its own pytest process and gate it.
run_domain() {
    local domain="$1" output status summary t0 secs
    [ -d "tests/$domain" ] || { printf '%-16s SKIP (no such domain)\n' "$domain"; return; }

    t0=$SECONDS
    # `timeout` returns 124 when it kills the run; treat that as a failure.
    # -rfs: failures first, then each skip with its reason, so a skip caused by a lost
    # dependency shows in the log instead of passing silently.
    output="$(timeout "$PER_DOMAIN_TIMEOUT" uv run --extra dev pytest "tests/$domain" -q -rfs -n "$(workers_for "$domain")" 2>&1)"
    status=$?
    secs=$((SECONDS - t0))
    summary="$(printf '%s' "$output" | grep -oE '[0-9]+ (passed|failed|skipped)|[0-9]+ errors?|no tests ran' | tr '\n' ' ')"
    [ -z "$summary" ] && summary="(no pytest summary; exit ${status})"
    summary="$summary(${secs}s)"

    if [ "$status" -eq 0 ]; then
        if is_known_failing "$domain"; then
            printf '%-16s NOW GREEN  %s\n' "$domain" "$summary"
            printf '@@result pass-unexpected %s\n' "$domain"
        else
            printf '%-16s ok         %s\n' "$domain" "$summary"
        fi
        printf '%s\n' "$output" | grep -E '^SKIPPED ' | sed "s/^/    [$domain] /" | head -n 40
        return
    fi

    if is_known_failing "$domain"; then
        printf '%-16s known-bad  %s\n' "$domain" "$summary"
        printf '@@result tolerated %s\n' "$domain"
    else
        printf '%-16s FAILED     %s\n' "$domain" "$summary"
        printf '@@result fail %s\n' "$domain"
        # Only the unexpected failures get their output echoed, so the log stays
        # readable while still showing what actually broke.
        print_failure_detail "$output"
    fi
}

# The custom authorizer's suite is its own uv package (it deploys flat, with
# its runtime deps coming from Lambda layers), so the backend-root run above
# never touches it. It gates like a green domain: this is the authorizer —
# an unrunnable or red suite here is how a broken route table reaches prod.
run_custom_authorizer() {
    local out status summary t0=$SECONDS
    printf '%s\n' "custom_authorizer (backend/src/auth/custom_authorizer, own package)"
    out="$(cd src/auth/custom_authorizer && timeout "$PER_DOMAIN_TIMEOUT" uv run --extra dev python -m pytest tests/ -q -rfs --no-cov 2>&1)"
    status=$?
    summary="$(printf '%s' "$out" | grep -oE '[0-9]+ (passed|failed|skipped)|[0-9]+ errors?|no tests ran' | tr '\n' ' ')(+$((SECONDS - t0))s)"
    if [ "$status" -eq 0 ]; then
        printf '%-16s ok         %s\n' "custom_authorizer" "$summary"
        printf '%s\n' "$out" | grep -E '^SKIPPED ' | sed 's/^/    [custom_authorizer] /' | head -n 40
    else
        printf '%-16s FAILED     %s\n' "custom_authorizer" "$summary"
        printf '@@result fail custom_authorizer\n'
        print_failure_detail "$out"
    fi
}

# Own-package suites that live under backend/src/<name>/tests rather than
# backend/tests/<name>, so the backend-root run never touches them. Like the
# authorizer, each is its own uv package (own uv.lock + venv, no editable
# backend install) so sibling flat modules (config, models, utils) don't leak
# in from other domains.
#
# WHY FILE-BY-FILE: the notifications suite's runtime modules use Lambda-style
# bare imports (``from config import Config``). Collecting the whole tests/ dir
# in ONE process lets the first test that imports a sibling-named module cache
# it in sys.modules, so a later file resolves ``config`` against the wrong
# module. Each file runs green in its own process, so we run one process per
# file — the same per-process philosophy the domain loop above uses, one level
# finer. shared_utilities comes from the layer source via PYTHONPATH (these
# packages declare it as a runtime layer, not a pip dep).
_SHARED_UTILS_PY="$REPO_ROOT/layers/shared-utilities/python"
run_own_package_suite() {
    local label="$1" pkg_dir="$2" t0=$SECONDS
    printf '%s\n' "$label (backend/src/$pkg_dir, own package, per-file)"
    local any_fail=0 combined=""
    for test_file in "src/$pkg_dir"/tests/test_*.py; do
        [ -f "$test_file" ] || continue
        local rel="${test_file#src/$pkg_dir/}"
        local out
        out="$(cd "src/$pkg_dir" && PYTHONPATH="$_SHARED_UTILS_PY" timeout "$PER_DOMAIN_TIMEOUT" \
            uv run --extra dev python -m pytest "$rel" -q -rf --no-cov \
            -o addopts="" -p no:cacheprovider 2>&1)"
        local st=$?
        if [ "$st" -ne 0 ]; then
            any_fail=1
            combined+="$out"$'\n'
        fi
    done
    if [ "$any_fail" -eq 0 ]; then
        printf '%-16s ok         (%ss)\n' "$label" "$((SECONDS - t0))"
    else
        printf '%-16s FAILED     (%ss)\n' "$label" "$((SECONDS - t0))"
        printf '@@result fail %s\n' "$label"
        print_failure_detail "$combined"
    fi
}

run_unit() {
    case "$1" in
        custom_authorizer) run_custom_authorizer ;;
        websocket_transport|notifications) run_own_package_suite "$1" "$1" ;;
        *) run_domain "$1" ;;
    esac
}
# In CI, a missing moto or hypothesis is an error, not a skip: 20+ config and integrations
# files carry `skipif(not HAS_MOTO)`, and a lost dev dependency would turn them into quiet
# skips. Locally (no CI) the tests keep their own skip.
if [ -n "${CI:-}" ] && ! uv run --extra dev python -c 'import moto, hypothesis' >/dev/null 2>&1; then
    printf 'FAIL: moto or hypothesis is not importable in the backend dev env, and CI is set.\n'
    uv run --extra dev python -c 'import moto, hypothesis' 2>&1 | tail -n 3
    exit 1
fi
t_all=$SECONDS
# Longest first, so the slowest domains do not start last and leave the other CPUs idle at the end.
mapfile -t by_weight < <(for u in "${units[@]}"; do printf '%s %s\n' "${UNIT_WEIGHTS[$u]:-$DEFAULT_WEIGHT}" "$u"; done \
    | sort -k1,1nr -k2,2 | cut -d' ' -f2)
run_pool run_unit "$jobs_n" "${by_weight[@]}"
mapfile -t unexpected_failures < <(pool_collect fail)
mapfile -t unexpected_passes < <(pool_collect pass-unexpected)
mapfile -t tolerated < <(pool_collect tolerated)
printf 'Wall time: %ss for %s suite(s).\n' "$((SECONDS - t_all))" "${#units[@]}"

printf '%s\n' "-------------------------------------------------------------"
[ "${#tolerated[@]}" -gt 0 ] && \
    printf 'Tolerated (known pre-existing failures): %s\n' "${tolerated[*]}"

exit_code=0

if [ "${#unexpected_failures[@]}" -gt 0 ]; then
    printf 'FAIL: domain(s) that should be green are failing: %s\n' "${unexpected_failures[*]}"
    exit_code=1
fi

if [ "${#unexpected_passes[@]}" -gt 0 ]; then
    printf 'FAIL: domain(s) now pass and must be removed from KNOWN_FAILING in %s: %s\n' \
        "scripts/ci/backend-domain-tests.sh" "${unexpected_passes[*]}"
    exit_code=1
fi

[ "$exit_code" -eq 0 ] && printf 'All gated backend domains are green.\n'
exit "$exit_code"
