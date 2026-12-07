/**
 * Human-readable labels for backend tool identifiers.
 *
 * Tools reach the client as MCP-qualified identifiers such as
 * `medialake-api___update_asset_tags`. Showing that raw string to a user is poor on
 * any surface, and actively bad on the approval card, where the label is part of how
 * someone decides whether to permit a write to their data.
 *
 * The raw identifier is still useful for support and debugging, so callers should
 * keep it available as clearly-labelled secondary information (a `title` attribute)
 * rather than dropping it.
 */

/** Separator MCP uses between the server name and the tool name. */
const MCP_SEPARATOR = '___';

/** Tokens that should stay upper-case rather than being sentence-cased. */
const ACRONYMS = new Set(['ui', 'id', 'api', 'url', 'ai', 'mcp', 's3']);

/**
 * Strip the MCP server prefix from a tool identifier.
 * `medialake-api___update_asset_tags` -> `update_asset_tags`
 */
export function stripToolNamespace(toolName: string): string {
  const i = toolName.indexOf(MCP_SEPARATOR);
  return i === -1 ? toolName : toolName.slice(i + MCP_SEPARATOR.length);
}

/**
 * Turn a tool identifier into a readable label.
 * `medialake-api___update_asset_tags` -> `Update asset tags`
 * `propose_ui_action`                 -> `Propose UI action`
 */
export function toolLabel(toolName: string | undefined | null): string {
  if (!toolName) return '';
  const bare = stripToolNamespace(toolName);
  const words = bare
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map((w) => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w.toLowerCase()));
  if (words.length === 0) return toolName;
  // Sentence case: capitalise the first word unless it is an acronym.
  const [first, ...rest] = words;
  const head = ACRONYMS.has(first.toLowerCase())
    ? first
    : first.charAt(0).toUpperCase() + first.slice(1);
  return [head, ...rest].join(' ');
}
