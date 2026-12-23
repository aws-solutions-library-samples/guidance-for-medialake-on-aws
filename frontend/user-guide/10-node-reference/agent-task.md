# Agent Task

`agent-task` · latest **1.0.0** · runs as `agentcore`

> Execute an AI agent task — the agent evaluates content, produces structured output or verdicts, and returns results downstream. Supports Prompts Service integration or inline instructions.

Execute an AI agent task — the agent evaluates content, produces structured output or verdicts, and returns results downstream. Supports Prompts Service integration or inline instructions.

### How it runs

The step is a Step Functions task-token wait. The node:

1. resolves the task instructions, inline or compiled by the Prompts Service;
2. starts a task run with a SigV4 `POST /agents/tasks` carrying C8's
   `TaskRunRequest`, keyed `Idempotency-Key: pipeline-{executionId}-{nodeRunId}`;
3. invokes the runtime the answer names (`runtimeArn`, `qualifier` `live`,
   `runtimeSessionId`) with the payload `{ "runId" }` only;
4. returns. The agents service answers the task token once when the run ends,
   with `payload_uri`, `status`, `runId`, `outputRef` and `verdict`.

A run whose cost needs approval answers `awaiting-approval`; the node does not
invoke the runtime, and the step stays parked until the run is approved and
finishes. A refused start or a failed invoke fails the step with
`AgentTaskStartRefused` or `RuntimeInvocationFailed`.

Contracts: `contracts/agent-runtime/task-run-request.schema.json` and
`task-run-start.schema.json`; `tests/test_task_request.py` checks the request
against the first.

### Identity and configuration

The node signs `POST /agents/tasks` with its own role. The agents service takes
the tenant from that role's `IntegrationTenantId` tag and refuses a body whose
`tenantId` differs (`ACTOR_MISMATCH`). The node finds the API from `API_ENDPOINT`
or `AGENTS_API_ENDPOINT`, falling back to the deploy worker's `MODELS_SERVICE_URL`
base.

### Tests

```bash
cd extensions/nodes/agent-task/1.0.0 && ../../../../infra/.venv/bin/python -m pytest tests -q
```

## Inputs

| Handle | Types | Description |
|---|---|---|
| `context` |  | Upstream data and asset context passed to the agent as untrusted content |

## Outputs

| Handle | Types | Description |
|---|---|---|
| `result` |  | Structured agent result (output or verdict) flowing downstream |

## Parameters

Mode: **config** — you set it in the settings form; **wired** — it arrives from an upstream node via a `{{…}}` reference and has no form control; **either** — both.

| Name | Label | Type | Mode | Default | Help | Description |
|---|---|---|---|---|---|---|
| `agent_reference` | Agent | `agent_reference` | config |  |  | The deployed agent to execute this task |
| `task_prompt_source` | Task Instructions Source | `select` | config | `inline` |  | Where the agent's task instructions come from |
| `task_prompt` | Task Instructions | `textarea` | config |  |  | Instructions for what the agent should do. Supports {{variables}}. Used when source is 'inline'. |
| `prompt_reference` | Prompt | `prompt_reference` | config |  |  | Reference to a Prompt Service prompt: its id and a major range (default ^1), a label or an exact version. Used when source is 'prompt_service'. |
| `tools_allowed` | Allowed Tools | `multiselect` | config |  |  | Constrain the agent to a subset of its configured tools. Leave empty to allow all of the agent's tools. |
| `timeout_seconds` | Timeout (seconds) | `number (integer)` | config | `300` |  | Maximum execution time before timeout (1-3600). Default: 300. |

## Versions

| Version | Released | Change | Notes |
|---|---|---|---|
| `1.0.0` | 2026-11-30 | feature | Initial release. Execute an AI agent task — the agent evaluates content, produces structured |

---

*Generated from the node's manifests and release records by `scripts/gen-node-reference.py`. Do not edit by hand — edit the source and regenerate (`make gen-docs`).*
