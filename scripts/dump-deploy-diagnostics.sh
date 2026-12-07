#!/usr/bin/env bash
# dump-deploy-diagnostics.sh — print WHY a deploy failed, into the log that is already
# being read.
#
# WHY THIS EXISTS
# A failed custom resource reports one bounded string to CloudFormation, and that string
# is all `cdk deploy` prints. Everything the resource actually knows — the request it
# sent, the response body it got, the per-row error codes, the full job document — is in
# a CloudWatch log group that the deploy names and nothing fetches. In CodeBuild nobody
# is watching a terminal to go and open it, so the build log ends at the summary and the
# diagnosis starts with an AWS console login.
#
# Concretely, on a test deployment the entire build-log evidence for a failed
# hydration was:
#
#   Message returned: Error: 2 entr(ies) failed to hydrate: person-entity-view@1.0.0
#   ... created nothing (state=failed): person-entity-view: no detail
#
# This pulls the rest of it into the same log: the failed CloudFormation events with
# their status reasons, then the recent ERROR/WARN lines from every Lambda and log group
# belonging to each failed stack — which includes the custom resource's own function and
# the CDK provider framework's log group.
#
# USAGE
#   scripts/dump-deploy-diagnostics.sh --prefix <prefix>-dev [options]
#
#   --prefix P     REQUIRED. Stack name prefix, i.e. '<resource_prefix>-<environment>'.
#   --region R     Region (default: $AWS_REGION / $AWS_DEFAULT_REGION / profile / us-east-1)
#   --profile P    AWS profile to use.
#   --minutes N    How far back to read logs (default 90).
#   --max-events N Log events printed per group (default 60).
#   --stack S      Only this stack. Repeatable. Default: every failed stack under --prefix.
#   -h, --help     This text.
#
# ALWAYS EXITS 0. This is diagnostics: it runs when something has already failed, and a
# non-zero exit here would either mask the real failure's exit code or fail a build that
# had otherwise succeeded. Every individual AWS call is allowed to fail without stopping
# the rest — a missing log group is normal (a Lambda that never ran has none) and must
# not prevent the next group from being read.

set -uo pipefail

PREFIX=""
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-}}"
PROFILE=""
MINUTES=90
MAX_EVENTS=60
STACKS=()

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)     PREFIX="${2:-}"; shift 2 ;;
        --prefix=*)   PREFIX="${1#*=}"; shift ;;
        --region)     REGION="${2:-}"; shift 2 ;;
        --region=*)   REGION="${1#*=}"; shift ;;
        --profile)    PROFILE="${2:-}"; shift 2 ;;
        --profile=*)  PROFILE="${1#*=}"; shift ;;
        --minutes)    MINUTES="${2:-}"; shift 2 ;;
        --minutes=*)  MINUTES="${1#*=}"; shift ;;
        --max-events) MAX_EVENTS="${2:-}"; shift 2 ;;
        --max-events=*) MAX_EVENTS="${1#*=}"; shift ;;
        --stack)      STACKS+=("${2:-}"); shift 2 ;;
        --stack=*)    STACKS+=("${1#*=}"); shift ;;
        -h|--help)    sed -n '2,43p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "dump-deploy-diagnostics.sh: unknown option '$1'" >&2; exit 0 ;;
    esac
done

if [ -z "$PREFIX" ] && [ ${#STACKS[@]} -eq 0 ]; then
    echo "dump-deploy-diagnostics.sh: --prefix is required (or at least one --stack)" >&2
    exit 0
fi

# Resolve the region once. The AWS CLI would otherwise resolve it per call, and a
# diagnostics run that silently reads a DIFFERENT region than the deploy wrote finds
# nothing and reports that as "no failures" — indistinguishable from success.
AWS_ARGS=(--no-cli-pager --output json)
[ -n "$PROFILE" ] && AWS_ARGS+=(--profile "$PROFILE")
if [ -z "$REGION" ]; then
    if [ -n "$PROFILE" ]; then
        REGION="$(aws configure get region --profile "$PROFILE" 2>/dev/null || true)"
    else
        REGION="$(aws configure get region 2>/dev/null || true)"
    fi
fi
REGION="${REGION:-us-east-1}"
AWS_ARGS+=(--region "$REGION")

aws_q() { aws "$@" "${AWS_ARGS[@]}" 2>/dev/null; }

rule() { printf '\n%s\n' "==============================================================================="; }

# Millisecond epoch for the log window. `date -d` (GNU) and `date -v` (BSD/macOS) take
# different flags, so compute the offset arithmetically from `date +%s` instead — that
# spelling is identical on the CodeBuild image and on a developer's Mac.
NOW_S="$(date +%s)"
START_MS=$(( (NOW_S - MINUTES * 60) * 1000 ))

rule
echo "DEPLOY DIAGNOSTICS"
echo "  region:      $REGION"
echo "  prefix:      ${PREFIX:-(explicit stacks only)}"
echo "  log window:  last ${MINUTES} minute(s)"
rule

# ---------------------------------------------------------------------------
# 1. Which stacks failed
# ---------------------------------------------------------------------------
if [ ${#STACKS[@]} -eq 0 ]; then
    echo "Looking for failed stacks with prefix '${PREFIX}'..."
    # DELETE_COMPLETE is excluded: a stack that rolled back and was cleaned up has no
    # events left worth reading, and including it makes every destroy look like a failure.
    #
    # `while read`, not `mapfile`: this runs in CodeBuild, where the buildspec shell is
    # /bin/sh and this script is invoked through `bash`. Keeping to POSIX-shell-compatible
    # constructs means the failure mode of picking up a different shell is nothing at all,
    # rather than "mapfile: command not found" followed by an empty stack list that this
    # script would then report as "no failed stacks" — i.e. as success, on a failed deploy.
    stack_list=$(
        aws_q cloudformation list-stacks \
            --stack-status-filter CREATE_FAILED ROLLBACK_IN_PROGRESS ROLLBACK_FAILED \
                ROLLBACK_COMPLETE DELETE_FAILED UPDATE_FAILED \
                UPDATE_ROLLBACK_IN_PROGRESS UPDATE_ROLLBACK_FAILED UPDATE_ROLLBACK_COMPLETE \
            --query "StackSummaries[?starts_with(StackName, \`${PREFIX}\`)].StackName" \
        | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin) or []))' 2>/dev/null
    )
    while IFS= read -r line; do
        [ -n "$line" ] && STACKS+=("$line")
    done <<< "$stack_list"
fi

if [ ${#STACKS[@]} -eq 0 ]; then
    echo "No failed stacks found under '${PREFIX}'."
    echo "If the deploy DID fail, the failure was outside CloudFormation (synth, asset"
    echo "publishing, or the completeness gate) — read the build log above this block."
    exit 0
fi

echo "Failed stack(s):"
for stack in "${STACKS[@]}"; do echo "  - $stack"; done

# ---------------------------------------------------------------------------
# 2. The failing events, with their reasons
# ---------------------------------------------------------------------------
for stack in "${STACKS[@]}"; do
    [ -z "$stack" ] && continue
    rule
    echo "FAILED RESOURCES — $stack"
    rule
    aws_q cloudformation describe-stack-events --stack-name "$stack" \
        --query 'StackEvents[?contains(ResourceStatus, `FAILED`)].[Timestamp,LogicalResourceId,ResourceType,ResourceStatus,ResourceStatusReason]' \
    | python3 -c '
import json, sys
try:
    rows = json.load(sys.stdin) or []
except Exception:
    sys.exit(0)
# Oldest first: CloudFormation reports the ROOT failure first in time and then a
# cascade of "Resource creation cancelled" for everything queued behind it. Newest-first
# ordering buries the one event that matters under the noise it caused.
for ts, logical, rtype, status, reason in reversed(rows):
    print(f"  {ts}  {status}  {logical} ({rtype})")
    if reason and "cancelled" not in reason.lower():
        print(f"      reason: {reason}")
' 2>/dev/null
done

# ---------------------------------------------------------------------------
# 3. The logs those resources wrote
# ---------------------------------------------------------------------------
for stack in "${STACKS[@]}"; do
    [ -z "$stack" ] && continue

    # Both resource types, because the interesting pair is split across them: the custom
    # resource's own function (an explicit AWS::Logs::LogGroup in PipelineHydrationStack,
    # named /aws/lambda/<prefix>-<env>-pipeline-hydration-instantiate) AND the CDK
    # provider framework's log group, which has a CloudFormation-generated random name
    # that cannot be guessed and so has to be discovered from the stack.
    groups=$(
        {
            aws_q cloudformation list-stack-resources --stack-name "$stack" \
                --query 'StackResourceSummaries[?ResourceType==`AWS::Logs::LogGroup`].PhysicalResourceId' \
            | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin) or []))' 2>/dev/null
            aws_q cloudformation list-stack-resources --stack-name "$stack" \
                --query 'StackResourceSummaries[?ResourceType==`AWS::Lambda::Function`].PhysicalResourceId' \
            | python3 -c 'import json,sys; print("\n".join("/aws/lambda/"+f for f in (json.load(sys.stdin) or [])))' 2>/dev/null
        } | sort -u
    )

    [ -z "$groups" ] && continue

    while IFS= read -r group; do
        [ -z "$group" ] && continue
        # ERROR/WARN/Traceback/Exception only. An unfiltered tail of a hydration run is a
        # few hundred INFO lines per entry, which in a build log is the same as no log at
        # all. The handler logs its response bodies and full job documents at ERROR
        # precisely so this filter keeps them.
        events=$(
            aws_q logs filter-log-events \
                --log-group-name "$group" \
                --start-time "$START_MS" \
                --filter-pattern '?ERROR ?Error ?WARN ?Traceback ?Exception ?FAILED' \
                --max-items "$MAX_EVENTS" \
                --query 'events[].[timestamp,message]' \
            | python3 -c '
import datetime, json, sys
try:
    rows = json.load(sys.stdin) or []
except Exception:
    sys.exit(0)
for ts, msg in rows:
    stamp = datetime.datetime.fromtimestamp(ts / 1000, datetime.UTC).strftime("%H:%M:%S")
    print(f"  {stamp}  {str(msg).rstrip()}")
' 2>/dev/null
        )
        if [ -n "$events" ]; then
            rule
            echo "LOGS — $group"
            echo "  (last ${MINUTES}m, ERROR/WARN only, max ${MAX_EVENTS} events)"
            rule
            printf '%s\n' "$events"
        fi
    done <<< "$groups"
done

rule
echo "END DEPLOY DIAGNOSTICS"
echo "Full, unfiltered logs (every INFO line, including each hydrate request and its"
echo "response body) are in the log groups listed above."
rule

exit 0
