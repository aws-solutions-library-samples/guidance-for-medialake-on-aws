# Agent Task

Execute an AI agent task — the agent evaluates content, produces structured output or verdicts, and returns results downstream. Supports Prompts Service integration or inline instructions.

## How it runs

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

## Identity and configuration

The node signs `POST /agents/tasks` with its own role. The agents service takes
the tenant from that role's `IntegrationTenantId` tag and refuses a body whose
`tenantId` differs (`ACTOR_MISMATCH`). The node finds the API from `API_ENDPOINT`
or `AGENTS_API_ENDPOINT`, falling back to the deploy worker's `MODELS_SERVICE_URL`
base.

## Tests

```bash
cd extensions/nodes/agent-task/1.0.0 && ../../../../infra/.venv/bin/python -m pytest tests -q
```
