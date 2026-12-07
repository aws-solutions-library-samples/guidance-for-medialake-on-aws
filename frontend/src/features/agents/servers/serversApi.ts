/**
 * MCP servers, their tools and the approvals queue.
 * Every POST carries a new Idempotency-Key. Secrets are write-only: a read
 * shows only when a key or client secret was set.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';

export type OwnerScope = 'platform' | 'tenant' | 'team' | 'user';
export type CredentialKind = 'none' | 'api-key' | 'user-delegated' | 'm2m';

export interface CredentialProfileView {
  kind: CredentialKind;
  provider?: string;
  scopes?: string[];
  apiKeyHeaderName?: string;
  apiKeyPrefix?: string;
  apiKeySetAt?: string | null;
  clientId?: string;
  clientSecretSetAt?: string | null;
  discoveryUrl?: string;
  issuer?: string;
  authorizationEndpoint?: string;
  tokenEndpoint?: string;
  callbackUrl?: string | null;
}

export interface McpServer {
  id: string;
  ownerScope: OwnerScope;
  teamId?: string | null;
  displayName: string;
  endpoint: string;
  credentialProfile?: CredentialProfileView;
  approvalStatus: 'pending' | 'approved' | 'rejected';
  riskTier?: 'low' | 'medium' | 'high';
  status: 'validating' | 'available' | 'suspended' | 'retired' | 'failed-validation';
  health?: 'healthy' | 'degraded' | 'unhealthy' | 'unknown';
  validationReport?: { reasons?: string[]; [k: string]: unknown };
  suspendedBy?: string | null;
  suspendedAt?: string | null;
}

export interface ToolDefinition {
  id: string;
  serverId: string;
  name: string;
  description?: string;
  effectClass: string;
  approvalNeed: 'never' | 'policy' | 'always';
  status: 'active' | 'quarantined' | 'retired';
  version: string;
}

export interface PendingAction {
  id: string;
  runId: string;
  toolRef: string;
  effectClass: string;
  summary?: string;
  approvalStatus: string;
  status: string;
  createdAt: string;
  expiresAt?: string | null;
}

export interface Registration {
  ownerScope: OwnerScope;
  teamId?: string;
  displayName: string;
  endpoint: string;
  credentialProfile: Record<string, unknown> & { kind: CredentialKind };
}

const key = () => ({ headers: { 'Idempotency-Key': crypto.randomUUID() } });
const enc = encodeURIComponent;

export const serverKeys = {
  list: (params: Record<string, string | undefined>) => ['agents', 'mcp-servers', params] as const,
  all: ['agents', 'mcp-servers'] as const,
  one: (id: string) => ['agents', 'mcp-servers', 'one', id] as const,
  tools: (serverId?: string) => ['agents', 'tools', serverId ?? 'all'] as const,
  pending: ['agents', 'actions', 'pending'] as const,
};

function query(params: Record<string, string | undefined>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v);
  const s = q.toString();
  return s ? `?${s}` : '';
}

export function useMcpServers(params: {
  ownerScope?: OwnerScope;
  teamId?: string;
  approvalStatus?: string;
}) {
  return useQuery({
    queryKey: serverKeys.list(params),
    queryFn: async () =>
      (await api.get<{ data: { items: McpServer[] } }>(`agents/mcp-servers${query(params)}`)).data
        .items,
    staleTime: 15_000,
  });
}

export function useMcpServer(serverId: string) {
  return useQuery({
    queryKey: serverKeys.one(serverId),
    queryFn: async () =>
      (await api.get<{ data: McpServer }>(`agents/mcp-servers/${enc(serverId)}`)).data,
    // A validating server is polled until its checks end.
    refetchInterval: (q) => (q.state.data?.status === 'validating' ? 5000 : false),
  });
}

export function useTools(serverId?: string) {
  return useQuery({
    queryKey: serverKeys.tools(serverId),
    queryFn: async () =>
      (await api.get<{ data: { items: ToolDefinition[] } }>(`agents/tools${query({ serverId })}`))
        .data.items,
    staleTime: 15_000,
  });
}

export function usePendingActions() {
  return useQuery({
    queryKey: serverKeys.pending,
    queryFn: async () =>
      (await api.get<{ data: { items: PendingAction[] } }>('agents/actions?status=pending')).data
        .items,
    staleTime: 15_000,
  });
}

export const registerServer = async (body: Registration): Promise<McpServer> =>
  (await api.post<{ data: McpServer }>('agents/mcp-servers', body, key())).data;

export const readServer = async (serverId: string): Promise<McpServer> =>
  (await api.get<{ data: McpServer }>(`agents/mcp-servers/${enc(serverId)}`)).data;

export type ServerCommand =
  | { command: 'approve'; decision: 'approve' | 'reject'; reason?: string }
  | { command: 'suspend'; reason: string }
  | { command: 'resume' }
  | { command: 'sync' }
  | { command: 'retire' };

/** One hook for the row and header actions; every list and the detail refetch after. */
export function useServerCommand(serverId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (cmd: ServerCommand) => {
      if (cmd.command === 'retire') return api.delete(`agents/mcp-servers/${enc(serverId)}`);
      const { command, ...body } = cmd;
      return api.post(`agents/mcp-servers/${enc(serverId)}/${command}`, body, key());
    },
    onSettled: async () => {
      await queryClient.invalidateQueries({ queryKey: serverKeys.all });
      await queryClient.invalidateQueries({ queryKey: ['agents', 'tools'] });
    },
  });
}

export function useReleaseTool() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (toolId: string) => api.post(`agents/tools/${enc(toolId)}/approve`, {}, key()),
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['agents', 'tools'] }),
  });
}
