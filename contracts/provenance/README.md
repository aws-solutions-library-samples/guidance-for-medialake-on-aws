# Provenance contract

The definitions live in `../events/provenance.defs.schema.json` (so every event
schema can `$ref` them with a plain relative reference). This directory holds
the golden fixtures that are not events:

- `fixtures/provenance.*.valid.json` — stamps as written on an artefact
  version. The fan-in fixture is the lower-thirds case: one written value,
  two model invocations (transcript prompt + vision prompt).
- `fixtures/attestation-payload.json` + `.canonical.txt` — the attestation
  payload and its RFC 8785 canonical bytes. **These bytes are frozen.** A
  signer built later signs exactly them; a verifier built later checks exactly
  them. Every runtime's `canonical_attestation_bytes` is tested against this
  file (`shared_utilities.provenance`, Models service `provenance.ts`, Java
  middleware `Provenance`).

Rules specific to this contract:

1. One stamp per **version**. Rows, vectors and search documents carry a
   reference to their version, never a copy of the stamp.
2. `contributions` is a list. A single `generatedBy` block cannot express a
   merged value and is not part of this contract.
3. `nameAtWrite` is a snapshot. Correlate renames through the owner's
   `nameRevision` history (`ResourceRenamed` events), never by rewriting stamps.
4. `producerLabel` is presentation only.
5. `assurance` is `asserted` until a deployment turns on attestation; readers
   treat an unknown `attestation.scheme` as `asserted`.

## Generated media (`origin: model`)

Media a user saves from a model generation (`POST /v1/models/jobs/{jobId}/save`)
is registered by the intake connector, because the connector's `ObjectIngested`
is what starts the default pipelines (proxy, thumbnail, embeddings). The Models
service therefore does not register it. Before it copies the object into intake
it **declares** the stamp to the owner:
`PUT /v1/assets/provenance-declarations {storageUri, producedBy}`. The
registration that later mints or attaches that URI records the declared stamp in
the same request that writes the representation. The stamp is still written once,
by the owner, at registration.

- Only allow-listed service principals may declare (`models-api` today, which
  may declare only `origin: model`). Each `derivedFrom` source is checked against
  the declaring tenant, and a foreign one is dropped.
- A declaration the owner refuses stops the save before any byte lands. A
  multi-output job declares every output first, then copies.
- The stamp's contribution carries the model and provider names as they were
  when the save ran (`model.nameAtWrite`, `provider`), the prompt as an
  `inlinePrompt`, the caller's `parameters`, and `invokedAt`. The actor is the
  user who saved.

### Storage and retention

| What | Where | Retention |
|---|---|---|
| The stamp, including the prompt (≤ 4096 characters) and parameters (≤ 4 KiB) | On the representation row in the assets table | As long as the representation exists |
| Pending declaration | `TENANT#{t}#PROVDECL` / `URI#{sha256(uri)}`, assets table | Consumed at registration; otherwise `purge_at` = 7 days |
| Full request payload | Models job record (`requestPayload` / `requestRef`) | Job TTL, 90 days |
| Graph | `InlinePrompt` vertex (content id + 280-character preview), `ModelInvocation`, `ModelVersion` | Replayable projection |
| Search | `provenance.{origin, model_ids, model_names, provider_ids, invocation_ids, inline_prompt_ids}` on the asset document | Re-projected on reindex |

The prompt is copied onto the stamp at save time because the job record expires
after 90 days, and a read-through would leave every older asset without its
prompt. S3 object tags (256-character values, restricted charset) never carry
the prompt.

**Assets saved before declarations existed** keep the connector stamp derived
from their `medialake-model-*` object tags: job id, `provider/model` coordinate
and sources, with empty names and no prompt. The UI shows those ids and says the
prompt was not recorded. Nothing is backfilled. The tags are still written, as
the fallback for any reader that sees the object without its registration.

## Inline prompts

`inlinePrompt` is a free-text prompt that no Prompt Service prompt owns. Its
`id` is `sha256:` of the full UTF-8 text, so identical prompts converge on one
identity and one graph vertex. `text` is capped at 4096 characters, `length` is
the full length, and `truncated` records whether the cap was applied. When an
owner receives a prompt that was not truncated, it recomputes the id from the
text rather than trusting the id it was sent.

## Agent writes (`origin: agent`)

An agent writes through the AgentCore Gateway, which calls the API as the
`agents-runtime` service on behalf of the user. The runtime sends the turn's
invocation id as `X-Agent-Invocation-Id`, and the gateway interceptor forwards it.
The owner honours the header only on the gateway path. It verifies the run with
`GET /v1/agents/invocations/{id}/verification` and requires that the run is live
(or finished within 10 minutes), belongs to the same tenant, and was launched by
the same user. Only then is the write stamped `origin: agent`, with `actor` set
to the agent, `agentRun` set to the verified facts (agent `nameAtWrite` and
revision, session, the user it acted for), and one owner-built contribution for
the agent's own model. Contributions in the request body are dropped: a tool
call's arguments are the model's words, not a record of calls. If verification
fails, the write is stamped as its principal, as before.
