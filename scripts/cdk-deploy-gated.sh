#!/usr/bin/env bash
# cdk-deploy-gated.sh — CI ONLY. Runs `cdk deploy` and always runs the
# completeness gate afterwards.
#
# THIS IS NOT THE DEPLOY PATH. A single `cdk deploy` is the deploy contract and
# requires nothing before it and nothing after it: LayerBuildStack triggers the
# layer builds during the deploy, UserInterfaceStack builds and publishes the
# frontend, the UI deployment construct writes aws-exports.json, InitialUserStack
# creates the first user and PipelineHydrationStack installs the default
# pipelines. `make deploy` therefore calls `cdk deploy` directly. Do not wire
# this into it.
#
# WHY IT EXISTS ANYWAY
# `cdk deploy` aborts on the first stack failure and never attempts the stacks
# still queued behind it, reporting the one failure rather than the N it
# abandoned. The environment then looks deployed while pieces are missing:
#
#   - test deployment, 2026-08-15: 3 of 41 stacks never attempted
#   - test deployment, 2026-08-24: 3 of 42 — the SAME three (UsersServiceStack,
#     InitialUserStack, DeprovisionStack), so no users table and every login
#     broke
#
# That condition cannot be detected from INSIDE the deploy: a checker stack would
# be abandoned along with everything else queued behind the failure. It needs an
# observer outside the run, which is what this is.
#
# It lives in CI because CI is automation — nobody waits on it and nobody has to
# remember it. For a human or an agent chasing a suspected partial deploy, the
# same check is one command: `make deploy-completeness-check`.
#
# USAGE (CI)
#   CDK_BIN="npx cdk" DEPLOY_GATE_PREFIX="<prefix>-dev" \
#     scripts/cdk-deploy-gated.sh --all --concurrency 3 --require-approval never
#
# `--profile` is sniffed out of the arguments and reused for the gate, so it only
# has to be given once.
#
# ENVIRONMENT
#   CDK_BIN              cdk entrypoint (default "cdk"; CI runs the pinned CLI through npx,
#                        `npx --yes --package aws-cdk@${CDK_CLI_VERSION} cdk`)
#   DEPLOY_GATE_PREFIX   only gate synthesized stacks with this name prefix
#   DEPLOY_GATE_MANIFEST cloud assembly manifest (default cdk.out/manifest.json)
#   AWS_REGION / AWS_DEFAULT_REGION   region for the gate; resolved from the
#                        profile when unset (the gate refuses to guess)
#
# EXIT STATUS
#   The deploy's status when the deploy failed, otherwise the gate's status.
#   A failed deploy keeps its own exit code so callers still see the real
#   failure, but the gate has run and reported by then either way.

# NOTE: no `set -e`. Surviving a failing `cdk deploy` long enough to run the
# gate is the entire point — a mid-run failure is precisely the case the gate
# exists to report, so aborting here would disable it exactly when it matters.
set -uo pipefail

CDK_BIN="${CDK_BIN:-cdk}"
GATE="scripts/check-deploy-completeness.py"

# The gate compares SYNTHESIZED against DEPLOYED, so it needs the cloud
# assembly, which cdk writes relative to the app directory (cdk.json lives at
# the repo root). Fail early and legibly rather than after a 20-minute deploy.
if [ ! -f cdk.json ]; then
    echo "cdk-deploy-gated.sh: must run from the repo root (no cdk.json here: $PWD)" >&2
    exit 2
fi
if [ ! -f "$GATE" ]; then
    echo "cdk-deploy-gated.sh: completeness gate not found at $GATE" >&2
    exit 2
fi

# Reuse the caller's --profile for the gate so it is not passed twice and
# cannot drift between the deploy and the check.
profile=""
prev=""
for arg in "$@"; do
    if [ "$prev" = "--profile" ]; then
        profile="$arg"
        break
    fi
    case "$arg" in
        --profile=*) profile="${arg#--profile=}"; break ;;
    esac
    prev="$arg"
done

# The gate refuses to guess a region — a wrong region finds no stacks and
# reports every one as "not deployed", which is a false alarm indistinguishable
# from the real signal. Resolve it here, once, where the profile is known.
region="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
if [ -z "$region" ]; then
    if [ -n "$profile" ]; then
        region="$(aws configure get region --profile "$profile" 2>/dev/null || true)"
    else
        region="$(aws configure get region 2>/dev/null || true)"
    fi
fi

# The deploy window's start. The gate fails a stack that is COMPLETE but was not
# written after this (a leftover from an earlier deploy that this run never reached).
deploy_started_at="$(date -u +%Y-%m-%dT%H:%M:%S+00:00)"

echo "==> cdk deploy $*"
JSII_DEPRECATED="${JSII_DEPRECATED:-quiet}" $CDK_BIN deploy "$@"
deploy_status=$?

if [ "$deploy_status" -ne 0 ]; then
    echo "==> cdk deploy exited $deploy_status — running the completeness gate anyway," >&2
    echo "    because an aborted deploy is exactly what it reports." >&2
fi

if [ -x infra/.venv/bin/python ]; then
    PY=infra/.venv/bin/python
else
    PY=python3
fi

gate_args=(--since "$deploy_started_at")
[ -n "$profile" ] && gate_args+=(--profile "$profile")
[ -n "$region" ] && gate_args+=(--region "$region")
[ -n "${DEPLOY_GATE_PREFIX:-}" ] && gate_args+=(--prefix "$DEPLOY_GATE_PREFIX")
[ -n "${DEPLOY_GATE_MANIFEST:-}" ] && gate_args+=(--manifest "$DEPLOY_GATE_MANIFEST")

echo "==> Checking deploy completeness (synthesized vs deployed stacks)..."
"$PY" "$GATE" "${gate_args[@]+"${gate_args[@]}"}"
gate_status=$?

if [ "$deploy_status" -ne 0 ]; then
    exit "$deploy_status"
fi
exit "$gate_status"
