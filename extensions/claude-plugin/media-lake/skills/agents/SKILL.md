---
name: agents
description: Hand a task to a Media Lake agent and follow it to its answer, including approvals or questions the agent raises. Use when the user asks Media Lake to do something an agent does (summarise, review, tag, run a workflow over many assets), or asks about a Media Lake agent run they started.
---

# Media Lake agents

Tools:

- `mcp__plugin_media-lake_media-lake__medialake-api___start_agent_run`
- `mcp__plugin_media-lake_media-lake__medialake-api___get_agent_run`
- `mcp__plugin_media-lake_media-lake__medialake-api___respond_to_agent_run`

A Media Lake agent runs inside Media Lake, with the user's own permissions (never more), and
the tools both you and the agent are allowed. It runs on its own: starting one returns at once.

## Start

Call `start_agent_run` with:

- `capability`: what the agent must be able to do, in a word or two (for example `summarise`,
  `review`, `tagging`). If no agent offers it, the call says so; tell the user rather than
  guessing another capability.
- `task`: the instruction, in plain words, as the user gave it.
- `inputs`: the data the agent needs, for example `{"assetIds": ["…"]}` from an earlier search.

Tell the user the agent has started and keep the returned `delegationId`.

## Follow

Call `get_agent_run` with the `delegationId`.

| Status | What to do |
|---|---|
| `started`, `running` | Still working. Wait a few seconds and call again; tell the user if it takes more than a minute. |
| An `interrupt` with `kind: input` | The agent asks a question (`message`). Ask the user, then answer with `respond_to_agent_run`: the interrupt's `runId`, `interruptId`, `kind: "message"` and `parts: [{"type": "text", "text": <the user's answer>}]`. |
| An `interrupt` with `kind: approval` | The agent wants to do something that needs a person's approval. Show the user `message` and `url`; the approval happens in Media Lake, not here. Call again once they say it is done. |
| `completed` | Present the answer from `parts`. |
| `failed`, `cancelled`, `partial` | Say what happened in one sentence and show any partial answer. |

## Never

- Never approve on the user's behalf, and never answer a question the agent asked the user.
- Never start the same task twice because a run is slow; follow the first one.
- Never pass credentials, tokens or other people's data in `inputs`.
