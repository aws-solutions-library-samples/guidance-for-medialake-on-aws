# interface-agent

Media Lake interface agent: the conversational entrypoint, an AgentCore Runtime container.

## The run contract

The runtime is invoked with `{ "runId" }` on the `live` endpoint and holds no
configuration of its own.

- **Context (C2).** `POST /agents/runs/{runId}/context`, SigV4-signed, with the
  run's token in `X-ML-Forwarded-Token`: the user's access token for a chat run
  (taken out of `forwardedProps.userAccessToken`), a machine token for task,
  child and external runs. The answer carries the agent version's
  instructions and skills, the pinned model and its fallbacks, the tool
  ceiling, the canonical history and the ingest cursors (`src/c2_client.py`).
- **Ingest (C2).** Events, assistant and tool messages and model usage go back
  in ordered batches (`POST /agents/runs/{runId}/events`, key
  `{runId}:{batchSequence}`), at most 1 MB a batch and 64 KB inline a payload;
  larger payloads go to the run store by reference. Before a pause the runtime
  flushes the pending tool call and exactly one interrupt event and waits for
  it to be accepted. An answer saying `cancelled` stops the run.
- **Stream (C3).** Only the AG-UI events of the constrained profile, with Media
  Lake content as `CUSTOM` `ml.part` events; a part the browser cannot show
  becomes the unsupported-content fallback (`src/c3_profile.py`).
- **Safety.** The runtime invokes only the pinned model or its fallbacks
  (`src/model_pin.py`). Every token and credential is registered with the
  run's redactor, which scrubs logs, errors and events and refuses a run-store
  write that still carries one (`src/run_redactor.py`). Logs carry
  identifiers, digests and sizes, never content (`src/log_capture.py`).

Contracts: `contracts/agent-runtime/` and `contracts/agent-message-parts/`.

## How it is deployed

- **Image and versions.** CodeBuild builds the image from `1.0.0/Dockerfile` into the
  agents ECR repository. Each image change creates one new runtime version per
  runtime (the JWT-inbound chat runtime and the IAM-inbound runtime for task,
  child and external runs), and the `live` endpoint of each points at the current
  version on every deploy.
- **The agent record.** The runtime holds no agent definition. PlatformSeeder
  (`infra/custom_resources/platform_seeder/`) seeds the interface agent, its three
  skills, the `medialake-api___*` tools built from
  `gateway/medialake-openapi.json`, and the model profiles. The instructions are
  `infra/custom_resources/platform_seeder/bundle/interface-instructions.md`.
- **Environment.** `ENVIRONMENT`, `API_ENDPOINT`, `GATEWAY_MCP_URL`, `RUN_STORE_BUCKET`,
  `RECORD_RUN_CONTENT`, `BEDROCK_MODEL_ID` (the seeded default only; a run calls
  its pinned model), `INTERFACE_AGENT_MEMORY_ID`, and for the IAM-inbound runtime
  `AGENTS_TOKEN_URL`, `AGENTS_RUNTIME_CLIENT_ID`, `AGENTS_RUNTIME_CLIENT_SECRET_ARN`
  and `AGENTS_RUNTIME_TOKEN_SCOPE` for the machine token. No secret value is in
  the environment.
- **Tracing.** With `agents.runtime_tracing_enabled`, the container exports
  OpenTelemetry through ADOT to X-Ray (the deploy turns Transaction Search on
  when it is off). GenAI message-content capture is off.

## Tests

```bash
cd extensions/agents/interface-agent/1.0.0 && ../../../../infra/.venv/bin/python -m pytest tests -q
```
