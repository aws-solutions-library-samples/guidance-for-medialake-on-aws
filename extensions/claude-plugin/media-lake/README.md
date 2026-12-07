# Media Lake for Claude

Search this Media Lake, read asset metadata and get player links from Claude, as yourself.
Every call runs with your own Media Lake permissions: what you cannot see or do in Media Lake,
Claude cannot either.

This ZIP was produced by your Media Lake deployment and already contains its address
(`.mcp.json`). It carries no credentials. You sign in to Media Lake in your browser the first
time Claude connects.

## Claude Desktop / claude.ai

1. Customize → Plugins → **Upload plugin** → choose this ZIP.
2. Open the plugin → **Connectors** tab → **Connect** next to *media-lake*.
3. Sign in to Media Lake in the browser window, review what Claude will be able to do, and
   choose **Allow**.

## Claude Code

Unzip, then:

```sh
claude --plugin-dir ./media-lake
```

Then `/mcp` → **media-lake** → **Authenticate**, and sign in to Media Lake in the browser.

## What Claude can do

- **Search** assets, moments inside them, and people (`search` skill).
- **Read metadata**: technical facts, transcripts and other time-coded lanes, editorial tags
  (`metadata` skill). Editing tags is the one write; Claude asks before doing it.
- **Playback links** into Media Lake's player at a moment (`play` skill). Claude never receives
  media or media file URLs; the player signs you in and plays.
- **Run Media Lake agents**: hand a task to an agent by what it does, follow it, and answer
  its questions (`agents` skill). Approvals happen in Media Lake.
- **Troubleshoot** access: who you are connected as, what you may do, and what to do about a
  sign-in or permission error (`troubleshoot` skill).

## Troubleshooting

| Symptom | Fix |
|---|---|
| "Authentication required" | Reconnect: Desktop → plugin → Connectors → Connect; Claude Code → `/mcp` → authenticate |
| "external MCP clients are not enabled for this tenant" | Your tenant administrator has not turned on MCP client access (Settings → Agents and tools → Policy → External MCP clients). |
| A tool is missing, or "the tool is not available" | Your tenant administrator has not allowed that tool for MCP clients. |
| "FORBIDDEN: …" | You lack that permission in Media Lake. Ask a Media Lake administrator. |
| Results from the wrong tenant | Switch the active tenant in Media Lake, then reconnect. |
| The connection window never opens | Pop-ups are blocked, or the Media Lake address in `.mcp.json` is not reachable from this machine. |

## Disconnecting

Desktop: plugin → Connectors → Disconnect. Claude Code: `/mcp` → media-lake → clear
authentication. Either revokes the connection's tokens at Media Lake.

License: MIT-0 (see `LICENSE`).
