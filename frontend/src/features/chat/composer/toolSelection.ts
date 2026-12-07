/**
 * Tool selection rules for the picker.
 */

export type ToolEffect =
  | 'read'
  | 'write'
  | 'destructive'
  | 'external-publish'
  | 'cost-incurring'
  | 'external-message'
  | string;

export interface ChatTool {
  toolId: string;
  displayName: string;
  enabled: boolean;
  effectClass: ToolEffect;
}

export interface ChatServer {
  serverId: string;
  displayName: string;
  ownerScope: 'platform' | 'tenant' | 'team' | 'user';
  teamId?: string | null;
  teamName?: string | null;
  availability?: {
    status: 'available' | 'needs-sign-in' | 'suspended' | 'unhealthy';
    reason?: string | null;
  };
  enabled: boolean;
  tools: ChatTool[];
}

export interface ToolSelection {
  configurationVersion: number;
  enabledServerIds: string[];
  disabledServerIds: string[];
  enabledToolIds?: string[];
  disabledToolIds?: string[];
}

/** At most 128 tools in one run's effective set. */
export const MAX_EFFECTIVE_TOOLS = 128;

export type ServerSwitchState = 'on' | 'off' | 'mixed';

export function serverSwitchState(tools: { enabled: boolean }[]): ServerSwitchState {
  const on = tools.filter((t) => t.enabled).length;
  return on === 0 ? 'off' : on === tools.length ? 'on' : 'mixed';
}

const without = (list: string[] | undefined, id: string) => (list ?? []).filter((x) => x !== id);

/**
 * The next selection after a flip. A server id goes into exactly one of the
 * server lists and a tool id into exactly one of the tool lists.
 * Flipping a server sets every tool: its tools' own entries are cleared, so the
 * earlier per-tool choice is not restored. A tool choice wins over its
 * server's, so a tool flip touches only the tool lists.
 */
export function nextSelection(
  current: ToolSelection,
  server: ChatServer,
  flip: { kind: 'server'; on: boolean } | { kind: 'tool'; toolId: string; on: boolean }
): ToolSelection {
  const next: ToolSelection = {
    configurationVersion: current.configurationVersion,
    enabledServerIds: [...current.enabledServerIds],
    disabledServerIds: [...current.disabledServerIds],
    enabledToolIds: [...(current.enabledToolIds ?? [])],
    disabledToolIds: [...(current.disabledToolIds ?? [])],
  };
  if (flip.kind === 'server') {
    next.enabledServerIds = without(next.enabledServerIds, server.serverId);
    next.disabledServerIds = without(next.disabledServerIds, server.serverId);
    (flip.on ? next.enabledServerIds : next.disabledServerIds).push(server.serverId);
    const ids = new Set(server.tools.map((t) => t.toolId));
    next.enabledToolIds = next.enabledToolIds!.filter((t) => !ids.has(t));
    next.disabledToolIds = next.disabledToolIds!.filter((t) => !ids.has(t));
    return next;
  }
  next.enabledToolIds = without(next.enabledToolIds, flip.toolId);
  next.disabledToolIds = without(next.disabledToolIds, flip.toolId);
  (flip.on ? next.enabledToolIds : next.disabledToolIds).push(flip.toolId);
  return next;
}

/** The servers as they would be after a flip, for counting and display. */
export function applyFlip(
  servers: ChatServer[],
  serverId: string,
  flip: { kind: 'server'; on: boolean } | { kind: 'tool'; toolId: string; on: boolean }
): ChatServer[] {
  return servers.map((s) => {
    if (s.serverId !== serverId) return s;
    const tools = s.tools.map((t) =>
      flip.kind === 'server'
        ? { ...t, enabled: flip.on }
        : t.toolId === flip.toolId
          ? { ...t, enabled: flip.on }
          : t
    );
    return { ...s, tools, enabled: tools.some((t) => t.enabled) };
  });
}

export const enabledToolCount = (servers: ChatServer[]) =>
  servers.reduce((n, s) => n + s.tools.filter((t) => t.enabled).length, 0);

/** The refusal names the servers to deselect, largest first. */
export function overLimit(servers: ChatServer[]): { count: number; servers: string[] } | null {
  const count = enabledToolCount(servers);
  if (count <= MAX_EFFECTIVE_TOOLS) return null;
  const named = servers
    .map((s) => ({ name: s.displayName, on: s.tools.filter((t) => t.enabled).length }))
    .filter((s) => s.on > 0)
    .sort((a, b) => b.on - a.on)
    .map((s) => s.name);
  return { count, servers: named };
}

export type ServerGroup = {
  key: string;
  label: { scope: ChatServer['ownerScope']; teamName?: string | null };
  servers: ChatServer[];
};

/** Platform, Tenant, Team (one group per team) and Personal. */
export function groupServers(servers: ChatServer[]): ServerGroup[] {
  const order: ChatServer['ownerScope'][] = ['platform', 'tenant', 'team', 'user'];
  const groups = new Map<string, ServerGroup>();
  for (const scope of order) {
    for (const s of servers.filter((x) => x.ownerScope === scope)) {
      const key = scope === 'team' ? `team:${s.teamName ? (s.teamId ?? s.teamName) : ''}` : scope;
      if (!groups.has(key))
        groups.set(key, {
          key,
          label: { scope, teamName: scope === 'team' ? s.teamName : null },
          servers: [],
        });
      groups.get(key)!.servers.push(s);
    }
  }
  return [...groups.values()];
}
