#!/bin/bash
set -uo pipefail

# Recovery helper for a wedged DataPlaneStack destroy: removes orphaned rules
# from the custom event bus and grants the S3 auto-delete custom-resource role
# the permissions it needs to finish emptying the pipeline-data bucket.
#
# DESTRUCTIVE — all deployment-specific inputs are REQUIRED; there are no
# hardcoded bus/bucket/role names. AWS_PROFILE selects credentials.
#
# Usage:
#   EVENT_BUS=<prefix>-dev-events \
#   PIPELINE_DATA_BUCKET=<bucket-name> \
#   AUTODELETE_ROLE=<CustomS3AutoDeleteObjects role name> \
#   ./recover_dataplane_destroy.sh

REGION="${AWS_REGION:-us-east-1}"

: "${EVENT_BUS:?EVENT_BUS is required (e.g. {prefix}-{env}-events)}"
: "${PIPELINE_DATA_BUCKET:?PIPELINE_DATA_BUCKET is required (pipeline-data bucket name)}"
: "${AUTODELETE_ROLE:?AUTODELETE_ROLE is required (CustomS3AutoDeleteObjects role name)}"

BUS="$EVENT_BUS"
BUCKET="$PIPELINE_DATA_BUCKET"
ROLE="$AUTODELETE_ROLE"

echo "=== 1. Delete orphaned rules on custom event bus ${BUS} ==="
RULES=$(aws events list-rules --event-bus-name "$BUS" --region "$REGION" --no-cli-pager \
  --query 'Rules[].Name' --output text 2>/dev/null)
for RULE in $RULES; do
  echo "-- rule: $RULE"
  TARGET_IDS=$(aws events list-targets-by-rule --rule "$RULE" --event-bus-name "$BUS" \
    --region "$REGION" --no-cli-pager --query 'Targets[].Id' --output text 2>/dev/null)
  if [ -n "$TARGET_IDS" ]; then
    echo "   removing targets: $TARGET_IDS"
    aws events remove-targets --rule "$RULE" --event-bus-name "$BUS" \
      --ids $TARGET_IDS --region "$REGION" --no-cli-pager 2>&1 || echo "   remove-targets failed"
  fi
  aws events delete-rule --name "$RULE" --event-bus-name "$BUS" \
    --region "$REGION" --no-cli-pager 2>&1 && echo "   DELETED rule $RULE" \
    || echo "   delete-rule failed for $RULE"
done

echo ""
echo "=== 2. Grant S3 auto-delete role the missing tagging/list/delete perms ==="
aws iam put-role-policy --role-name "$ROLE" --region "$REGION" --no-cli-pager \
  --policy-name "UnblockAutoDelete" \
  --policy-document "{
    \"Version\": \"2012-10-17\",
    \"Statement\": [
      {
        \"Effect\": \"Allow\",
        \"Action\": [
          \"s3:GetBucketTagging\",
          \"s3:GetBucket*\",
          \"s3:List*\",
          \"s3:DeleteObject*\",
          \"s3:GetObject*\",
          \"s3:AbortMultipartUpload\"
        ],
        \"Resource\": [
          \"arn:aws:s3:::${BUCKET}\",
          \"arn:aws:s3:::${BUCKET}/*\"
        ]
      }
    ]
  }" 2>&1 && echo "   policy attached" || echo "   put-role-policy failed"

echo ""
echo "=== Done. Now retry the stack deletion, e.g.: aws cloudformation delete-stack --stack-name <prefix>-<env>-DataPlaneStack ==="
