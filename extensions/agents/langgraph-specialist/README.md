# langgraph-specialist

Media Lake LangGraph specialist: task, child and external-agent runs on a second agent
framework, an AgentCore Runtime container with IAM inbound.

It exists to show that an agent's framework is a deployment detail: a
capability can move between this runtime and the Strands one with no change to its callers
or the browser.

## The run contract

The same contract as the [interface agent](../interface-agent/README.md)'s IAM-inbound runs:

- **Invoke.** `{ "runId" }` on the `live` endpoint, signed by an agents worker or the API.
  Chat (AG-UI) input is refused with `CHAT_NOT_SERVED`; chat runs route to the JWT-inbound
  runtime.
- **Context (C2).** `POST /agents/runs/{runId}/context`, SigV4-signed with the container
  role, carrying a machine token from the agents runtime client. The API accepts the call
  only when the role is the runtime role of the run's pinned deployment.
- **Run.** `RunStarted` is recorded first, so a run already cancelled never calls the model.
  A LangGraph `StateGraph` with one `model` node runs the version's instructions over the task
  with the run's pinned model, trying the pinned fallbacks in order on a throttle or an
  unavailable model.
- **Ingest (C2).** The answer as a `text` part, its usage, and the terminal status, in
  ordered, idempotent batches (`Idempotency-Key: {runId}:{batchSequence}`).

It calls no gateway tools, like the Strands task path.

## Shared code

`adapter.py`, `c2_client.py`, `run_redactor.py`, `model_pin.py` and `c3_profile.py`, and the
transport and machine-token section of `runtime_io.py`, are copies of the interface agent's.
`tests/test_adapter_conformance.py` and `tests/test_container.py` fail when a copy drifts, so
change both runtimes together.

## Tests

- `make test-agent-runtime` runs the suite against the pinned `requirements.txt` (real
  LangGraph).
- `./scripts/ci/node-suites.sh langgraph-specialist` runs it in the backend environment, where
  the graph tests skip.

## Seeded agent

PlatformSeeder seeds the platform agent `{prefix}_{env}_langgraph_specialist`, version
`1.0.0`, capability `text.summarise`, with one deployment on the `rp-langgraph-task` runtime
profile.
