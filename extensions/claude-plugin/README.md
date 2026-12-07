# Claude plugin source

The source of the per-deployment Claude plugin.

```text
.claude-plugin/marketplace.json   local marketplace "media-lake-local" for development; not in the ZIP
media-lake/
  .claude-plugin/plugin.json      name, version (bump with releases that change the plugin)
  .mcp.json.tmpl                  the server entry; __MCP_URL__ is rendered at build time
  skills/{search,metadata,play,collections,review,troubleshoot,agents}/SKILL.md
  README.md, LICENSE
```

Nothing here is deployment-specific except `__MCP_URL__`. The UIStack build step
(`infra/constructs/edge/automated_ui_deployment.py`) renders `.mcp.json` with the deployment's
own `https://<ui host>/mcp`, zips the `media-lake/` folder (one top-level directory: Claude
Desktop's upload refuses the marketplace wrapper) as `media-lake-claude-plugin.zip` and publishes it at
`/downloads/media-lake-claude-plugin.zip` on the UI distribution. Settings → AI assistants links
to it.

The server entry contains only the URL. Claude identifies itself to the OAuth front with CIMD, so
no `oauth.clientId` is needed, and none should be added (Claude Desktop drops it anyway).

Skills name tools as Claude sees them inside a plugin:
`mcp__plugin_media-lake_media-lake__medialake-api___<operationId>`, where `operationId` is from
`extensions/agents/interface-agent/gateway/medialake-openapi.json`. `backend/tests/agents/unit/`
checks that the tool names a skill mentions exist in the spec.

Validate locally (placeholder URL):

```sh
sed 's#__MCP_URL__#https://example.invalid/mcp#' media-lake/.mcp.json.tmpl > media-lake/.mcp.json
claude plugin validate media-lake
rm media-lake/.mcp.json
```
