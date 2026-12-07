#!/bin/bash
set -uo pipefail

# Clean up orphaned per-pipeline IAM roles (detach policies, boundary, delete).
#
# DESTRUCTIVE — role names are REQUIRED arguments; there is no hardcoded
# deployment default. AWS_PROFILE selects credentials.
#
# Usage:
#   ./cleanup_pipe_roles.sh <role-name> [<role-name> ...]
#   e.g../cleanup_pipe_roles.sh <prefix>-dev-pipe-role-<pipeline-id>
#
# Optional: BOUNDARY_POLICY_ARN — when set, the remaining
# PermissionsBoundaryUsageCount for that policy is printed at the end.

REGION="${AWS_REGION:-us-east-1}"

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <role-name> [<role-name> ...]" >&2
  echo "  Deletes the given per-pipeline IAM roles. No hardcoded defaults." >&2
  exit 1
fi

ROLES=("$@")

for ROLE in "${ROLES[@]}"; do
  echo "=== Processing $ROLE ==="

  echo "-- removing permissions boundary"
  aws iam delete-role-permissions-boundary --role-name "$ROLE" --region "$REGION" --no-cli-pager 2>&1 || echo "   (no boundary or already removed)"

  echo "-- detaching managed policies"
  ATTACHED=$(aws iam list-attached-role-policies --role-name "$ROLE" --region "$REGION" --no-cli-pager --query 'AttachedPolicies[].PolicyArn' --output text 2>/dev/null)
  for ARN in $ATTACHED; do
    echo "   detaching $ARN"
    aws iam detach-role-policy --role-name "$ROLE" --policy-arn "$ARN" --region "$REGION" --no-cli-pager 2>&1 || echo "   detach failed"
  done

  echo "-- deleting inline policies"
  INLINE=$(aws iam list-role-policies --role-name "$ROLE" --region "$REGION" --no-cli-pager --query 'PolicyNames[]' --output text 2>/dev/null)
  for P in $INLINE; do
    echo "   deleting inline $P"
    aws iam delete-role-policy --role-name "$ROLE" --policy-name "$P" --region "$REGION" --no-cli-pager 2>&1 || echo "   delete inline failed"
  done

  echo "-- removing from instance profiles"
  IPS=$(aws iam list-instance-profiles-for-role --role-name "$ROLE" --region "$REGION" --no-cli-pager --query 'InstanceProfiles[].InstanceProfileName' --output text 2>/dev/null)
  for IP in $IPS; do
    echo "   removing from instance profile $IP"
    aws iam remove-role-from-instance-profile --instance-profile-name "$IP" --role-name "$ROLE" --region "$REGION" --no-cli-pager 2>&1 || echo "   remove failed"
  done

  echo "-- deleting role"
  aws iam delete-role --role-name "$ROLE" --region "$REGION" --no-cli-pager 2>&1 && echo "   DELETED $ROLE" || echo "   delete role FAILED for $ROLE"
  echo ""
done

if [ -n "${BOUNDARY_POLICY_ARN:-}" ]; then
  echo "=== Done. Remaining boundary usage count for ${BOUNDARY_POLICY_ARN}: ==="
  aws iam get-policy --policy-arn "$BOUNDARY_POLICY_ARN" --region "$REGION" --no-cli-pager --query 'Policy.PermissionsBoundaryUsageCount' --output text 2>&1
else
  echo "=== Done. (Set BOUNDARY_POLICY_ARN to also print the boundary usage count.) ==="
fi
