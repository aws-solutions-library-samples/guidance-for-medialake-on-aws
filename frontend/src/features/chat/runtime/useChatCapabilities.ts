/**
 * Chat Capability Registry data plane.
 *
 * Fetches the resolved registry for an agent — the enabled mention types and the
 * action catalog — from `GET /agents/{agentId}/chat-capabilities`. Drives the
 * composer's `@` vocabulary and the generic action-card renderer, replacing the
 * hard-coded action union and the "every routable type is a mention" behavior.
 *
 * Same freshness posture as the mention capabilities document: React Query
 * `staleTime` aligned to the server cache, refetch on focus.
 */
import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';

export type CapabilityGate = 'auto' | 'confirm' | 'interrupt';
export type CapabilityChannel = 'tool' | 'data';
export type CapabilitySurface = 'inline' | 'standalone';

export interface ResolvedActionCapability {
  type: string;
  label: string;
  description: string;
  payloadSchema: Record<string, unknown>;
  plane: string;
  gate: CapabilityGate;
  autoApplyMs: number | null;
  arrivalPath: string | null;
  surface: CapabilitySurface;
  channel: CapabilityChannel;
  supersedes: string[];
  customRenderer: string | null;
}

export interface ResolvedMentionCapability {
  type: string;
  label: string;
  defaultKey: string | null;
  searchable: boolean;
}

export interface ResolvedChatCapabilities {
  agentId: string;
  actions: ResolvedActionCapability[];
  mentions: ResolvedMentionCapability[];
}

export const CHAT_CAPABILITIES_STALE_MS = 60 * 1000;

export const chatCapabilitiesKey = (agentId: string | undefined) =>
  ['agents', agentId, 'chat-capabilities'] as const;

/** Fetch and cache the resolved chat capability registry for an agent. */
export function useChatCapabilities(agentId: string | undefined) {
  return useQuery({
    queryKey: chatCapabilitiesKey(agentId),
    enabled: Boolean(agentId),
    queryFn: async () => {
      const response = await api.get<ApiResponse<ResolvedChatCapabilities>>(
        `agents/${agentId}/chat-capabilities`
      );
      return response.data;
    },
    staleTime: CHAT_CAPABILITIES_STALE_MS,
    refetchOnWindowFocus: true,
  });
}
