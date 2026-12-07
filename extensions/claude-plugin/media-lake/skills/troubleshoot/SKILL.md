---
name: troubleshoot
description: Work out why a Media Lake tool call failed or returned less than expected (sign-in, permissions, wrong tenant, nothing found). Use when a Media Lake tool returns an error, the user says results are missing, or the user asks who they are connected as.
---

# Troubleshooting Media Lake access

Tool: `mcp__plugin_media-lake_media-lake__medialake-api___get_context`.

Call `get_context` first. It tells you who the connection acts as (`name`, `id`), the active
tenant (`tenantName`, `tenantId`), the user's teams, and `can`: a summary of what the user may
do, by area. Every Media Lake tool runs with exactly these permissions.

## By symptom

| What you see | What it means | What to tell the user |
|---|---|---|
| `AUTHENTICATION_REQUIRED` or a `401` | The connection's sign-in expired or was revoked | Reconnect: in Claude Desktop, Customize → Plugins → Media Lake → Connectors → Connect; in Claude Code, `/mcp` → media-lake → authenticate |
| `FORBIDDEN: …` | The user lacks a permission in Media Lake (see `can`) | Name the permission (for example `assets:update` to edit tags) and suggest asking a Media Lake administrator. Do not retry. |
| `POLICY_DENIED: external MCP clients are not enabled for this tenant` | The tenant has not turned on access for Claude and other MCP clients | Ask a Media Lake tenant administrator to turn it on: **Settings → Agents and tools → Policy → External MCP clients** (they also choose which tools clients may use). Do not retry until they have. |
| `POLICY_DENIED: the tool is not available in this run`, or a tool you expect is missing from the list | The tenant administrator has not allowed that tool for MCP clients | Name the tool and suggest asking the administrator to allow it under **External MCP clients**. Do not try another tool to get around it. |
| `LIMIT_EXCEEDED` | The tenant has its maximum of open MCP client sessions | Wait a few minutes (idle sessions close on their own) and try again |
| `NOT_FOUND` | The id is wrong, or the item belongs to a tenant the user is not active in | Check the id; if it came from the user, ask where they saw it |
| Results from the wrong tenant, or `tenantName` is not the one expected | The connection acts in the user's **active** tenant | Switch the active tenant in Media Lake (the tenant switcher in the app), then reconnect so the new choice applies |
| A field or section is missing | It may be unrecorded, or the user may not be allowed to read it | Compare with `can`; never describe an unauthorized field as absent |
| `INVALID_TIME_RANGE` | A moment outside the asset's duration | Re-read the moment's `startMs`/`endMs` from the source row |
| `SERVICE_ERROR` or `UNAVAILABLE` | Media Lake had a problem | Try once more; if it persists, tell the user to contact their Media Lake administrator |

## Never

- Never ask the user for a password, a token, an API key or a code. Sign-in happens in the
  browser, with Media Lake, not in this conversation.
- Never try to work around a `FORBIDDEN` with another tool or another id.
- Never present a guess as a fact about the user's permissions; quote `can`.
