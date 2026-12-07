#!/usr/bin/env python3
"""One-off generator for the event schemas and fixtures.

Faithful to the AsyncAPI 3.0.0 message definitions: DetailBase +
each message's own fields. Writes contracts/events/<name>.schema.json plus
contracts/events/fixtures/<name>.valid.json and <name>.invalid.json.

Run from the contracts/ directory:  python scripts/gen_agent_events.py
This file is a build helper; the schemas and fixtures it writes are the
deliverables. Kept in-tree so the generation is reproducible and reviewable.
"""

from __future__ import annotations

import json
from pathlib import Path

EVENTS = Path(__file__).resolve().parent.parent / "events"
FIX = EVENTS / "fixtures"

SOURCE = "media-lake.agents"
TERMINAL = ["completed", "failed", "cancelled", "partial", "outcome-unknown"]

DETAIL_BASE_REQUIRED = [
    "tenant_id",
    "event_id",
    "correlation_id",
    "performed_by",
    "schema_version",
    "occurred_at",
]

DETAIL_BASE_PROPS = {
    "tenant_id": {
        "type": "string",
        "description": "The run or resource tenant; SYSTEM when there is none.",
    },
    "event_id": {"type": "string", "description": "Producer-minted uuid; consumer dedup key."},
    "correlation_id": {"type": "string"},
    "causation_id": {"type": "string"},
    "performed_by": {
        "type": "string",
        "description": "The acting user, or pipeline:{pipelineId} for task runs; never overwritten by the service principal (CQ-08).",
    },
    "acting_service": {
        "type": "string",
        "description": "The service principal that executed it, when different.",
    },
    "schema_version": {"type": "string"},
    "occurred_at": {"type": "string", "format": "date-time"},
    "trace_id": {"type": "string"},
}

# name -> (detailType, description, own_required[list], own_props{dict}, extra_detail_keywords{dict})
EVENTS_SPEC: dict[str, tuple] = {
    "agent-created": (
        "AgentCreated",
        "An agent registry entry was created.",
        ["agent_id", "owner_scope"],
        {"agent_id": {"type": "string"}, "owner_scope": {"type": "string"}},
        {},
    ),
    "agent-version-published": (
        "AgentVersionPublished",
        "An immutable agent version was published.",
        ["agent_id", "version", "digest"],
        {
            "agent_id": {"type": "string"},
            "version": {"type": "string"},
            "digest": {"type": "string"},
        },
        {},
    ),
    "agent-deleted": (
        "AgentDeleted",
        "An agent was deleted (retired). Consumed by templates lineage (closed table keyed by source and detail-type; reads detail.agent_id). On DetailBase, so performed_by replaces today's deleted_by.",
        ["agent_id"],
        {"agent_id": {"type": "string"}},
        {},
    ),
    "agent-deployment-changed": (
        "AgentDeploymentChanged",
        (
            "An operator added or changed a deployment, or the health worker changed its health. "
            "One event per change; routing-changed covers tenant routing and region, status-changed covers draining "
            "and reactivation."
        ),
        ["agent_id", "deployment_id", "change"],
        {
            "agent_id": {"type": "string"},
            "deployment_id": {"type": "string"},
            "change": {
                "type": "string",
                "enum": [
                    "created",
                    "weight-changed",
                    "routing-changed",
                    "status-changed",
                    "health-changed",
                    "retired",
                ],
            },
            "health": {"type": "string", "enum": ["healthy", "degraded", "unhealthy", "unknown"]},
        },
        {},
    ),
    "mcp-server-registered": (
        "McpServerRegistered",
        "An MCP server was registered and is validating.",
        ["server_id", "owner_scope", "approval_status"],
        {
            "server_id": {"type": "string"},
            "owner_scope": {"type": "string"},
            "approval_status": {"type": "string"},
        },
        {},
    ),
    "mcp-server-approved": (
        "McpServerApproved",
        "An approver decided on a pending MCP server. One event per decision.",
        ["server_id", "decision"],
        {
            "server_id": {"type": "string"},
            "decision": {"type": "string", "enum": ["approved", "rejected"]},
        },
        {},
    ),
    "mcp-server-suspended": (
        "McpServerSuspended",
        "An MCP server was suspended; its tools are hidden and refused from the next call.",
        ["server_id"],
        {"server_id": {"type": "string"}, "reason": {"type": "string"}},
        {},
    ),
    "mcp-server-retired": (
        "McpServerRetired",
        "An MCP server was retired; its target, credential provider and secret are removed.",
        ["server_id"],
        {"server_id": {"type": "string"}},
        {},
    ),
    "tool-quarantined": (
        "ToolQuarantined",
        "A re-sync found a tool's definition changed; it is hidden and refused until released.",
        ["server_id", "tool_id", "previous_digest", "new_digest"],
        {
            "server_id": {"type": "string"},
            "tool_id": {"type": "string"},
            "previous_digest": {"type": "string"},
            "new_digest": {"type": "string"},
        },
        {},
    ),
    "skill-created": (
        "SkillCreated",
        "A skill registry entry was created.",
        ["skill_id", "owner_scope"],
        {"skill_id": {"type": "string"}, "owner_scope": {"type": "string"}},
        {},
    ),
    "skill-version-published": (
        "SkillVersionPublished",
        "An immutable skill version was published.",
        ["skill_id", "version", "digest"],
        {
            "skill_id": {"type": "string"},
            "version": {"type": "string"},
            "digest": {"type": "string"},
        },
        {},
    ),
    "skill-deleted": (
        "SkillDeleted",
        "A skill was deleted. Consumed by templates lineage (reads detail.skill_id). On DetailBase, so performed_by replaces today's deleted_by.",
        ["skill_id"],
        {"skill_id": {"type": "string"}},
        {},
    ),
    "model-profile-changed": (
        "ModelProfileChanged",
        "A model profile was added, edited or retired.",
        ["model_profile_id", "change"],
        {
            "model_profile_id": {"type": "string"},
            "change": {"type": "string", "enum": ["added", "edited", "retired"]},
        },
        {},
    ),
    "tenant-agent-policy-updated": (
        "TenantAgentPolicyUpdated",
        "The tenant agent policy changed.",
        ["policy_version"],
        {
            "policy_version": {"type": "integer"},
            "changed_fields": {"type": "array", "items": {"type": "string"}},
        },
        {},
    ),
    "agent-task-completed": (
        "AgentTaskCompleted",
        "A task run finished. Consumed by the agents task-callback worker, which answers the Step Functions task token.",
        ["run_id", "status"],
        {
            "run_id": {"type": "string"},
            "status": {"type": "string", "enum": TERMINAL},
            "output_ref": {"type": "string"},
            "verdict": {"type": "string"},
        },
        {},
    ),
    "agent-human-review-needed": (
        "AgentHumanReviewNeeded",
        (
            "A run asked for a human review. Consumed by the reviews domain; field names are "
            "the ones _command_from_agent_event reads (backend/src/reviews/workers/reviews_events/handler.py). "
            "agent_execution_id carries the run id, because the consumer never reads run_id. "
            "queue_id names the queue (default: the review type's, then General); assignees are "
            "optional, and without them the review waits in its queue."
        ),
        ["asset_ids", "type_id", "agent_id", "agent_execution_id", "run_id"],
        {
            "asset_ids": {"type": "array", "minItems": 1, "items": {"type": "string"}},
            "type_id": {"type": "string"},
            "assignees": {"type": "array", "items": {"type": "string"}},
            "title": {"type": "string"},
            "agent_id": {"type": "string"},
            "agent_execution_id": {
                "type": "string",
                "description": "The run id, under the key the consumer reads.",
            },
            "run_id": {"type": "string"},
            "on_behalf_of": {"type": "string"},
            "agent_context": {"type": "string"},
            "queue_id": {"type": "string", "description": "Queue the review goes to; optional."},
        },
        {},
    ),
    "agent-interrupt-opened": (
        "AgentInterruptOpened",
        (
            "A run paused, or an interrupt opened on an external run (Pause and resume). Not emitted for a relayed interrupt. "
            "The notifications domain consumes it through a bridge, using the interrupt url. Never carries tokens or a provider authorization URL."
        ),
        [
            "interrupt_id",
            "run_id",
            "run_kind",
            "root_run_kind",
            "kind",
            "url",
            "expires_at",
            "approver",
        ],
        {
            "interrupt_id": {"type": "string"},
            "run_id": {"type": "string"},
            "run_kind": {"type": "string", "enum": ["chat", "task", "child", "external"]},
            "root_run_kind": {
                "type": "string",
                "enum": ["chat", "task", "external"],
                "description": (
                    "The kind of the run's root run, which decides how a child is treated: a child's own run_kind is child "
                    "whatever its root. Added so the bridge can tell a chat-rooted child from a task-rooted one."
                ),
            },
            "kind": {"type": "string", "enum": ["approval", "input", "authorization"]},
            "message": {"type": "string"},
            "url": {"type": "string", "description": "The Media Lake interrupt page."},
            "expires_at": {"type": "string", "format": "date-time"},
            "approver": {
                "type": "object",
                "description": "Who may answer. Exactly one of user_id or team_ids is set.",
                "properties": {
                    "user_id": {"type": "string"},
                    "team_ids": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        {},
    ),
    "agent-interrupt-resolved": (
        "AgentInterruptResolved",
        "A paused run's interrupt was answered, abandoned or expired.",
        ["interrupt_id", "run_id", "status"],
        {
            "interrupt_id": {"type": "string"},
            "run_id": {"type": "string"},
            "status": {"type": "string", "enum": ["answered", "abandoned", "expired"]},
            "answered_by": {"type": "string"},
        },
        {},
    ),
    "agent-audit-recorded": (
        "AgentAuditRecorded",
        (
            "Every unsampled audit record. Never carries tokens, codes or secrets. "
            "Consumed by the audit domain, which drops events lacking tenant_id. Carries run_content_read among its audit_type values."
        ),
        ["audit_type", "outcome"],
        {
            "audit_type": {
                "type": "string",
                "enum": [
                    "run_started",
                    "run_start_refused",
                    "run_ended",
                    "delegation_started",
                    "delegation_ended",
                    "model_invoked",
                    "tool_discovered",
                    "tool_called",
                    "skill_resolved",
                    "policy_decided",
                    "approval_requested",
                    "approval_decided",
                    "interrupt_opened",
                    "interrupt_resolved",
                    "action_started",
                    "action_ended",
                    "data_changed",
                    "registry_changed",
                    "oauth_attempt_started",
                    "oauth_attempt_completed",
                    "oauth_connection_revoked",
                    "run_content_read",
                ],
            },
            "outcome": {
                "type": "string",
                "enum": [
                    "requested",
                    "authorized",
                    "denied",
                    "started",
                    "completed",
                    "failed",
                    "cancelled",
                    "partial",
                    "outcome-unknown",
                ],
            },
            "session_id": {"type": "string"},
            "run_id": {"type": "string"},
            "parent_run_id": {"type": "string"},
            "invocation_id": {"type": "string"},
            "action_id": {"type": "string"},
            "idempotency_key": {"type": "string"},
            "actor_id": {"type": "string"},
            "subject_id": {"type": "string"},
            "policy_decision_id": {"type": "string"},
            "registry_snapshot_id": {"type": "string"},
            "agent_version": {"type": "string"},
            "skill_versions": {"type": "array", "items": {"type": "string"}},
            "deployment_id": {"type": "string"},
            "resource": {"type": "string"},
            "payload_ref": {
                "type": "string",
                "description": "S3 reference for large detail, with a digest.",
            },
        },
        {},
    ),
}

# Base DetailBase values each valid fixture carries.
BASE_FIXTURE = {
    "tenant_id": "t-acme",
    "event_id": "evt-01J8Z4K2R1",
    "correlation_id": "corr-7f3a",
    "performed_by": "user-aria",
    "schema_version": "2",
    "occurred_at": "2026-08-25T10:15:00Z",
    "x_extension_field": "unknown fields must be ignored, never rejected",
}

# Own-field fixture values per event.
FIXTURE_OWN: dict[str, dict] = {
    "agent-created": {"agent_id": "ag-01", "owner_scope": "tenant"},
    "agent-version-published": {
        "agent_id": "ag-01",
        "version": "1.0.0",
        "digest": "sha256:" + "a" * 64,
    },
    "agent-deleted": {"agent_id": "ag-01"},
    "agent-deployment-changed": {
        "agent_id": "ag-01",
        "deployment_id": "dep-01",
        "change": "health-changed",
        "health": "degraded",
    },
    "mcp-server-registered": {
        "server_id": "srv-01",
        "owner_scope": "user",
        "approval_status": "pending",
    },
    "mcp-server-approved": {"server_id": "srv-01", "decision": "approved"},
    "mcp-server-suspended": {"server_id": "srv-01", "reason": "noisy"},
    "mcp-server-retired": {"server_id": "srv-01"},
    "tool-quarantined": {
        "server_id": "srv-01",
        "tool_id": "tool-01",
        "previous_digest": "sha256:" + "a" * 64,
        "new_digest": "sha256:" + "b" * 64,
    },
    "skill-created": {"skill_id": "sk-01", "owner_scope": "platform"},
    "skill-version-published": {
        "skill_id": "sk-01",
        "version": "1.0.0",
        "digest": "sha256:" + "b" * 64,
    },
    "skill-deleted": {"skill_id": "sk-01"},
    "model-profile-changed": {"model_profile_id": "mp-01", "change": "added"},
    "tenant-agent-policy-updated": {
        "policy_version": 3,
        "changed_fields": ["unattendedApproverTeamIds"],
    },
    "agent-task-completed": {
        "run_id": "run-01",
        "status": "completed",
        "output_ref": "s3://bkt/out.json",
        "verdict": "pass",
    },
    "agent-human-review-needed": {
        "asset_ids": ["ast-01J8Z4K2QW3RS"],
        "type_id": "review-type-triage",
        "assignees": ["user-reviewer"],
        "title": "Review flagged asset",
        "agent_id": "ag-01",
        "agent_execution_id": "run-01",
        "run_id": "run-01",
        "on_behalf_of": "user-aria",
        "agent_context": "The agent flagged possible licensing issues.",
    },
    "agent-interrupt-opened": {
        "interrupt_id": "int-01",
        "run_id": "run-01",
        "run_kind": "task",
        "root_run_kind": "task",
        "kind": "approval",
        "message": "Approve destructive delete?",
        "url": "https://console.example.com/interrupts/int-01",
        "expires_at": "2026-08-26T10:15:00Z",
        "approver": {"team_ids": ["team-ops"]},
    },
    "agent-interrupt-resolved": {
        "interrupt_id": "int-01",
        "run_id": "run-01",
        "status": "answered",
        "answered_by": "user-ops",
    },
    "agent-audit-recorded": {
        "audit_type": "run_content_read",
        "outcome": "completed",
        "run_id": "run-01",
        "actor_id": "user-aria",
        "resource": "run-store/t-acme/run-01",
    },
}

# What to drop from the valid fixture's detail to produce the invalid one.
INVALID_DROP: dict[str, str] = {
    "agent-created": "agent_id",
    "agent-version-published": "digest",
    "agent-deleted": "agent_id",
    "agent-deployment-changed": "change",
    "mcp-server-registered": "approval_status",
    "mcp-server-approved": "decision",
    "mcp-server-suspended": "server_id",
    "mcp-server-retired": "server_id",
    "tool-quarantined": "new_digest",
    "skill-created": "skill_id",
    "skill-version-published": "version",
    "skill-deleted": "skill_id",
    "model-profile-changed": "change",
    "tenant-agent-policy-updated": "policy_version",
    "agent-task-completed": "status",
    "agent-human-review-needed": "agent_id",
    "agent-interrupt-opened": "approver",
    "agent-interrupt-resolved": "status",
    "agent-audit-recorded": "audit_type",
}


def build_schema(name: str) -> dict:
    detail_type, desc, own_req, own_props, extra = EVENTS_SPEC[name]
    props = dict(DETAIL_BASE_PROPS)
    props.update(own_props)
    detail = {
        "type": "object",
        "required": DETAIL_BASE_REQUIRED + own_req,
        "properties": props,
    }
    detail.update(extra)
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://example.com/contracts/events/{name}.schema.json",
        "title": detail_type,
        "description": desc + " Source media-lake.agents; open-content (unknown fields ignored).",
        "type": "object",
        "required": ["detail-type", "source", "detail"],
        "properties": {
            "detail-type": {"const": detail_type},
            "source": {"const": SOURCE},
            "detail": detail,
        },
    }


def build_valid_fixture(name: str) -> dict:
    detail_type = EVENTS_SPEC[name][0]
    detail = dict(BASE_FIXTURE)
    detail.update(FIXTURE_OWN[name])
    return {"detail-type": detail_type, "source": SOURCE, "detail": detail}


def build_invalid_fixture(name: str) -> dict:
    fixture = build_valid_fixture(name)
    drop = INVALID_DROP[name]
    fixture["detail"].pop(drop, None)
    return fixture


def main() -> None:
    FIX.mkdir(parents=True, exist_ok=True)
    for name in EVENTS_SPEC:
        (EVENTS / f"{name}.schema.json").write_text(
            json.dumps(build_schema(name), indent=2) + "\n", encoding="utf-8"
        )
        (FIX / f"{name}.valid.json").write_text(
            json.dumps(build_valid_fixture(name), indent=2) + "\n", encoding="utf-8"
        )
        (FIX / f"{name}.invalid.json").write_text(
            json.dumps(build_invalid_fixture(name), indent=2) + "\n", encoding="utf-8"
        )
    print(f"wrote {len(EVENTS_SPEC)} event schemas and {2 * len(EVENTS_SPEC)} fixtures")


if __name__ == "__main__":
    main()
