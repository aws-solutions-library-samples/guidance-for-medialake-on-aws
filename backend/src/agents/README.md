# agents (Agent Fabric service)

The agents domain: the registries (agents, skills, tools, model profiles,
runtime profiles), chat sessions, runs and their pauses, actions and approvals,
cost facts, and the workers that move them. One Lambda serves the REST API under
`/agents`; the AgentCore runtimes call back into it over C2.

## Layout

| Path | What it holds |
|---|---|
| `api/routes/` | The C1 routes (`registry.py`, `sessions.py`, `runs.py`, `interrupts_actions.py`, `cost.py`, `skills.py`) and the runtime-facing C2 and C8 routes (`service_routes.py`). `_factory.py` builds the services. |
| `domain/` | Services and rules, free of AWS: `runs.py` (run lifecycle, ingest order), `ingest_effects.py` (what an accepted batch does), `interrupts.py`, `actions.py`, `sessions.py`, `cost.py`, `state_machines.py`, `models.py`. |
| `infra/` | DynamoDB repositories (`fabric_repositories.py`), the run store, the run catalog assembler (`run_catalog.py`), the pricing client, the cost-facts repository and the cold-tier mappings. |
| `workers/` | Stream dispatcher, outbox relay, run archiver and purge, cost-fact archiver, pricing worker, expiry job, resume worker, task callback, tenant deprovision, and the dev-only live-check MCP fixture. |

## Contracts

- **C1**, the browser and admin API: `docs/api/agents.yaml`.
- **C2**, the runtime's context fetch and ingest: `contracts/agent-runtime/`.
  `POST /agents/runs/{runId}/context` and `POST /agents/runs/{runId}/events` are
  SigV4-signed by the runtime role the run is pinned to.
- **C3**, the message parts the chat renders: `contracts/agent-message-parts/`.
- **C8**, the pipeline task start: `POST /agents/tasks`, signed by the
  agent-task node's role.

## A run, end to end

1. `POST /agents/runs` (chat) or `POST /agents/tasks` (pipeline) assembles the
   run's catalog (agent version, model, tools, deployment) and creates the run.
2. The runtime fetches its context, then ingests ordered batches. Each newly
   accepted batch stores its events (`EVENT#{sequence}`), appends assistant and
   tool messages to the chat session, opens an interrupt and pauses the run on
   `ApprovalRequested`, `AuthorizationRequired` or `InputRequired`, and records
   usage as cost facts priced through the shared rates API. A replayed batch
   changes nothing.
3. A person answers on the chat or on `/interrupts/{interruptId}`; a chat run
   resumes through `POST /agents/runs/{runId}/input`, other runs through the
   resume worker.
4. A terminal batch ends the run. A task run's callback answers the pipeline's
   task token.

## Tests

```bash
cd backend && uv run --extra dev pytest tests/agents -q -p no:cacheprovider --no-cov
```

Run one backend domain per pytest process; the suite refuses a mixed run.
