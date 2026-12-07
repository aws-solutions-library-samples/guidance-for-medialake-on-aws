/**
 * Blocks API — saved subgraphs. Mirrors presetHooks.
 *
 * A block is a named set of nodes with the edges between them and the
 * `{{nodes.<alias>…}}` references that cross those edges. See the backend
 * `domain/blocks.py` for the contract; this file is only the transport.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import { createQueryKeys } from '@/shared/api';

export type BlockOrigin = 'system' | 'tenant';

export interface BlockMember {
  memberId: string;
  nodeType: string;
  version: string;
  alias: string;
  label: string;
  /** Relative to the block's top-left. */
  position: { x: number; y: number };
  /** Opaque, manifest-keyed — preserved verbatim across the wire. */
  configuration: Record<string, unknown>;
  faceOverrides?: Record<string, unknown> | null;
  face_overrides?: Record<string, unknown> | null;
}

export interface BlockEdge {
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
}

export interface BlockPort {
  memberId: string;
  handle: string;
  kinds: string[];
  label: string;
}

/** A pointer to an existing node preset — reused, not copied. */
export interface NodePresetRef {
  presetId: string;
  /** Pins a system preset's immutable version; omitted → its latest. */
  version?: string | null;
}

/** What one member gets from a block preset: a node preset first, then an overlay. */
export interface BlockPresetMember {
  nodePreset?: NodePresetRef | null;
  /** Partial settings. Never `{{nodes.…}}` references — presets change settings, not wiring. */
  configuration: Record<string, unknown>;
}

export interface BlockPreset {
  presetId: string;
  name: string;
  description: string;
  /** Keyed by the block's `memberId`. */
  members: Record<string, BlockPresetMember>;
}

export interface Block {
  blockId: string;
  name: string;
  description: string;
  icon: string;
  origin: BlockOrigin;
  ownerTenantId: string | null;
  tags: string[];
  category: string;
  members: BlockMember[];
  edges: BlockEdge[];
  inputs: BlockPort[];
  outputs: BlockPort[];
  presets: BlockPreset[];
  /** A system block's text by locale: `name`, `members.<memberId>.label`, `presets.<id>.name`. */
  translations?: Record<string, Record<string, string>>;
  revision: number;
  version: string;
  deprecated: boolean;
  deleted: boolean;
  deletedAt: string | null;
  createdBy: string;
  createdAt: string;
  updatedAt: string;
}

export interface SaveBlockRequest {
  name: string;
  description?: string;
  icon?: string;
  tags?: string[];
  category?: string;
  members: BlockMember[];
  edges: BlockEdge[];
}

export const blockKeys = createQueryKeys<{ includeDeprecated?: boolean }>('node-blocks');

export function useBlocks(includeDeprecated = false) {
  return useQuery({
    queryKey: blockKeys.list({ includeDeprecated }),
    queryFn: async () => {
      const qs = includeDeprecated ? '?includeDeprecated=true' : '';
      const response = await api.get<ApiResponse<{ items: Block[] }>>(`nodes/blocks${qs}`);
      return response.data.items;
    },
    staleTime: 60_000,
  });
}

export function useBlock(blockId: string | null | undefined) {
  return useQuery({
    queryKey: blockKeys.detail(blockId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<Block>>(`nodes/blocks/${blockId}`);
      return response.data;
    },
    enabled: !!blockId,
  });
}

export function useSaveBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (body: SaveBlockRequest) => {
      const response = await api.post<ApiResponse<Block>>('nodes/blocks', body);
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: blockKeys.all });
    },
  });
}

export function useDeleteBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (blockId: string) => {
      await api.delete(`nodes/blocks/${blockId}`);
      return blockId;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: blockKeys.all });
    },
  });
}

export interface UpdateBlockRequest {
  name?: string;
  description?: string;
  icon?: string;
  tags?: string[];
  category?: string;
  /** Replaces the contents — "save my selection over this block". Send `edges` with it. */
  members?: BlockMember[];
  edges?: BlockEdge[];
  presets?: BlockPreset[];
  expectedRevision?: number;
}

export function useUpdateBlock() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ blockId, body }: { blockId: string; body: UpdateBlockRequest }) => {
      const response = await api.patch<ApiResponse<Block>>(`nodes/blocks/${blockId}`, body);
      return response.data;
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: blockKeys.all });
    },
  });
}
