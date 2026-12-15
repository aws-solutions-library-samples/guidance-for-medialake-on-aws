/**
 * The Media Lake tools the Claude plugin's skills use (plugin 2.0.0, merge 5).
 *
 * When a tenant administrator first turns MCP clients on, these are ticked, so the
 * plugin works with one switch; the administrator can untick any of them. The agent-run
 * tools (start_agent_run, get_agent_run, respond_to_agent_run) are always offered to MCP
 * clients and are not listed. A test keeps this list equal to what the skills name.
 */
export const PLUGIN_TOOL_IDS: readonly string[] = [
  'add_comment',
  'add_to_collection',
  'create_collection',
  'get_asset',
  'get_collection',
  'get_context',
  'get_playback',
  'list_asset_segments',
  'list_collection_items',
  'list_collections',
  'list_comments',
  'remove_from_collection',
  'resolve_refs',
  'search_assets',
  'search_collection',
  'show_assets',
  'update_asset',
  'update_asset_details',
].map((name) => `medialake-api___${name}`);

/**
 * The permissions those tools' routes require. Preselected as the external permission
 * cap on first enable: with no cap an external run holds only agents:invoke, so
 * the plugin could list its tools but every call would be refused. The cap only narrows:
 * each call still runs with the user's own permissions. A test keeps this list equal to
 * what the routes require.
 */
export const PLUGIN_PERMISSIONS: readonly string[] = [
  'assets.comments:read',
  'assets.comments:write',
  'assets:read',
  'assets:update',
  'collections.items:add',
  'collections.items:list',
  'collections.items:remove',
  'collections:create',
  'collections:list',
  'collections:read',
  'search:read',
];
