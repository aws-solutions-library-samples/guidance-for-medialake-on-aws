"""Seed platform data — content-review skill + tool.

Run:
    AGENTS_TABLE_NAME={prefix}-{env}-agents AWS_PROFILE=<profile> python -m seed_content_review

Requires: AWS credentials with DynamoDB write access to the agents table.
All deployment inputs come from environment variables — there are no
committed defaults (a defaulted table/profile would silently seed a
specific deployment's table).
"""

import os
import sys

import boto3


def _require_env(name: str, hint: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Error: {name} environment variable is required ({hint}). No default exists.")
    return value


TABLE_NAME = _require_env("AGENTS_TABLE_NAME", "e.g. {prefix}-{env}-agents")
# No default region — unset means the standard AWS resolution chain (profile
# config / AWS_DEFAULT_REGION). boto3 raises NoRegionError if none resolves,
# so the seed can never silently target a hardcoded region's table.
REGION = os.environ.get("AWS_REGION") or None
# No default profile — unset means the standard AWS credential chain.
PROFILE = os.environ.get("AWS_PROFILE") or None


def seed():
    """Seed content-review skill and tool catalog entry."""
    session = boto3.Session(profile_name=PROFILE, region_name=REGION)
    table = session.resource("dynamodb").Table(TABLE_NAME)

    print(f"Seeding platform skills into {TABLE_NAME}...")

    # 1. content-review tool catalog entry
    tool_entry = {
        "PK": "TENANT#platform",
        "SK": "TOOL#tool_content_review",
        "tool_id": "tool_content_review",
        "name": "Content Review",
        "description": "Evaluates content against authored review criteria and returns a structured Verdict {decision, scores, feedback, suggestions}.",
        "category": "review",
        "execution_mechanism": "in_runtime",
        "read_only": True,
        "assignment_guard": None,
        "record_type": "tool_catalog",
    }
    table.put_item(Item=tool_entry)
    print("  + tool_content_review")

    # 2. content-review skill
    skill_entry = {
        "PK": "TENANT#platform",
        "SK": "SKILL#skill_content_review#META",
        "skill_id": "skill_content_review",
        "tenant_id": "platform",
        "name": "content-review",
        "description": "Evaluates content against authored review criteria. Produces a structured Verdict: {decision: pass|fail|needs_human, scores, feedback, suggestions}. Used by Agent Review pipeline nodes.",
        "current_version": "v1",
        "published_versions": ["v1"],
        "tool_bindings": ["tool_content_review", "tool_asset_metadata_read"],
        "origin": "platform",
        "assignment_guard": None,
        "tags": ["review", "qa", "content", "verdict"],
        "created_at": "2026-07-16T16:00:00.000000+00:00",
        "updated_at": "2026-07-16T16:00:00.000000+00:00",
        "created_by": "platform",
        "record_type": "skill",
    }
    table.put_item(Item=skill_entry)
    print("  + skill_content_review (v1)")

    # 3. Skill version record
    version_entry = {
        "PK": "TENANT#platform",
        "SK": "SKILLVER#skill_content_review#v1",
        "skill_id": "skill_content_review",
        "version": "v1",
        "s3_key": "skills/platform/content-review/v1/manifest.json",
        "instructions_hash": "platform-seed",
        "tool_bindings": ["tool_content_review", "tool_asset_metadata_read"],
        "manifest": {
            "name": "content-review",
            "version": "v1",
            "description": "Structured content review producing pass/fail/needs_human verdicts",
            "triggers": ["review", "qa", "evaluate", "score"],
            "verdict_schema": {
                "decision": {"type": "string", "enum": ["pass", "fail", "needs_human"]},
                "scores": {"type": "object", "description": "Criterion-level scores (0-100)"},
                "feedback": {"type": "string", "description": "Human-readable summary"},
                "suggestions": {"type": "array", "items": {"type": "string"}},
            },
        },
        "released_at": "2026-07-16T16:00:00.000000+00:00",
        "published_by": "platform",
        "record_type": "skill_version",
    }
    table.put_item(Item=version_entry)
    print("  + skill_content_review version v1")

    print("Platform seed complete.")


if __name__ == "__main__":
    seed()
