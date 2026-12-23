# Agents

The chat-first Space: the user's conversations with the assistant on the far left and the
selected conversation beside them, with no menu. It opens at `/s/agents/`; the path below that
names the selected conversation (`/s/agents/<session id>`), so leaving and returning restores
it. The chat runtime lives in the shell, so a run started in Console keeps running here.

## When to use

For users whose work is asking the assistant: it gives the conversation the whole screen
below the top bar. Opening it needs the entry permission `spaces.agents:open`.

## Gotchas

- The results tabs, session status and the page tool are not in this version.
- Without `agents:read` and `agents:invoke` the Space shows a notice instead of the
  conversation, because every assistant call would be refused.
