/** Grouping for the ToolPicker: active tools by server. */
import type { ToolDefinition } from '../types';

const MEDIA_LAKE = 'medialake-api';
const SCOPE_ORDER = ['platform', 'tenant', 'team', 'user'];

export interface PickerServer {
  id: string;
  displayName: string;
  ownerScope: string;
}

export interface ToolGroup {
  key: string;
  label: string;
  tools: ToolDefinition[];
}

/** Active tools grouped by server: Media Lake, then by owner scope and name. */
export function groupTools(tools: ToolDefinition[], servers: PickerServer[]): ToolGroup[] {
  const byId = new Map(servers.map((s) => [s.id, s]));
  const groups = new Map<string, ToolGroup & { order: [number, string] }>();
  for (const tool of tools) {
    if ((tool.status ?? 'active') !== 'active') continue;
    const server = byId.get(tool.serverId);
    const mediaLake = tool.serverId === MEDIA_LAKE;
    const label = mediaLake ? 'TOOLS.MEDIA_LAKE' : (server?.displayName ?? tool.serverId);
    const scope = mediaLake ? -1 : SCOPE_ORDER.indexOf(server?.ownerScope ?? 'tenant');
    if (!groups.has(tool.serverId)) {
      groups.set(tool.serverId, { key: tool.serverId, label, tools: [], order: [scope, label] });
    }
    groups.get(tool.serverId)!.tools.push(tool);
  }
  return [...groups.values()]
    .sort((a, b) => a.order[0] - b.order[0] || a.order[1].localeCompare(b.order[1]))
    .map((g) => ({
      key: g.key,
      label: g.label,
      tools: [...g.tools].sort((x, y) => x.name.localeCompare(y.name)),
    }));
}
