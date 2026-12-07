/**
 * Pipeline state inspection — read-only.
 *
 * `GET pipelines/{id}/state` lists a scope's groups (pipeline and step scopes
 * without a group) or documents, and `GET pipelines/{id}/state/document` returns
 * one value. There are no write routes: state is written only by the pipeline's
 * own steps. A sensitive value comes back `redacted` unless the caller may edit
 * the pipeline; a value over 1 MiB comes back `truncated`.
 *
 * Plain `useQuery` sub-resource hooks, like the step-artifacts hook: these are
 * cursor-paged reads under one pipeline, not an entity collection, so
 * `createResourceHooks`' CRUD shape does not fit them.
 *
 * Also the one write the State dialog makes, `useSavePipelineStateSettings`: it
 * changes `settings.state` on the STORED definition (through the ordinary
 * pipeline update), leaving the canvas's unsaved graph edits alone.
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import { pipelineKeys } from './index';
import type { PipelineStateSettingsRequest } from '../model/pipelineSettings';

/** The scopes the inspection routes address. */
export type PipelineStateScope = 'pipeline' | 'step' | 'execution' | 'trigger';
/** Which namespace to read: what the deployed version writes, or test runs'. */
export type PipelineStateNamespace = 'deployed' | 'test';

export interface PipelineStateWriter {
  nodeId?: string;
  version?: string;
  instanceId?: string;
  executionId?: string;
  nodeRunId?: string;
}

export interface PipelineStateGroupSummary {
  group: string;
  gk: string;
  documents: number;
  updatedAt: string;
}

export interface PipelineStateDocumentSummary {
  name: string;
  group?: string | null;
  kind?: 'doc' | 'counter';
  status?: string | null;
  revision: number;
  sizeBytes?: number;
  overflow?: boolean;
  sensitive?: boolean;
  writer?: PipelineStateWriter;
  updatedAt?: string | null;
  /** Epoch seconds. */
  expiresAt?: number | null;
}

export interface PipelineStateListResponse {
  stateEnabled: boolean;
  scope: PipelineStateScope;
  ns?: string;
  partitions?: number;
  group?: string | null;
  gk?: string | null;
  /** Present when the scope's groups were listed. */
  groups?: PipelineStateGroupSummary[];
  /** Present when one group's (or execution's) documents were listed. */
  items?: PipelineStateDocumentSummary[];
  nextCursor: string | null;
}

export interface PipelineStateDocument extends PipelineStateDocumentSummary {
  value: Record<string, unknown> | null;
  redacted: boolean;
  truncated: boolean;
}

export interface PipelineStateAddress {
  scope: PipelineStateScope;
  /** The raw group value. */
  group?: string;
  /**
   * The encoded group, as the group listing returns it. Wins over `group`; it is
   * how the empty group of an ungrouped pipeline (`_`) is addressed.
   */
  gk?: string;
  instanceId?: string;
  executionId?: string;
  ns?: PipelineStateNamespace;
}

export interface PipelineStateListQuery extends PipelineStateAddress {
  prefix?: string;
  limit?: number;
  cursor?: string | null;
}

function searchOf(fields: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(fields)) {
    if (value !== undefined && value !== null && value !== '') search.set(key, String(value));
  }
  return search.toString();
}

function addressFields(address: PipelineStateAddress) {
  return {
    scope: address.scope,
    group: address.gk ? undefined : address.group,
    gk: address.gk,
    instanceId: address.scope === 'step' ? address.instanceId : undefined,
    executionId: address.scope === 'execution' ? address.executionId : undefined,
    ns: address.ns && address.ns !== 'deployed' ? address.ns : undefined,
  };
}

/** Whether an address names everything its scope needs. */
export function isAddressComplete(address: PipelineStateAddress): boolean {
  if (address.scope === 'step') return !!address.instanceId;
  if (address.scope === 'execution') return !!address.executionId;
  return true;
}

export const pipelineStateKeys = {
  all: (pipelineId: string) => [...pipelineKeys.detail(pipelineId), 'state'] as const,
  list: (pipelineId: string, query: string) =>
    [...pipelineStateKeys.all(pipelineId), 'list', query] as const,
  document: (pipelineId: string, query: string) =>
    [...pipelineStateKeys.all(pipelineId), 'document', query] as const,
};

/** One page of a scope's groups or documents. */
export function usePipelineStateList(
  pipelineId: string | undefined,
  query: PipelineStateListQuery,
  options: { enabled?: boolean } = {}
) {
  const qs = searchOf({
    ...addressFields(query),
    prefix: query.prefix,
    limit: query.limit,
    cursor: query.cursor,
  });
  return useQuery({
    queryKey: pipelineStateKeys.list(pipelineId ?? '', qs),
    queryFn: async ({ signal }) => {
      const response = await api.get<ApiResponse<PipelineStateListResponse>>(
        `pipelines/${encodeURIComponent(pipelineId!)}/state?${qs}`,
        { signal }
      );
      return response.data;
    },
    enabled: (options.enabled ?? true) && !!pipelineId && isAddressComplete(query),
    staleTime: 15 * 1000,
    retry: false,
  });
}

/** One document's value (or the reason it is withheld). */
export function usePipelineStateDocument(
  pipelineId: string | undefined,
  address: PipelineStateAddress & { name?: string },
  options: { enabled?: boolean } = {}
) {
  const qs = searchOf({ ...addressFields(address), name: address.name });
  return useQuery({
    queryKey: pipelineStateKeys.document(pipelineId ?? '', qs),
    queryFn: async ({ signal }) => {
      const response = await api.get<ApiResponse<PipelineStateDocument>>(
        `pipelines/${encodeURIComponent(pipelineId!)}/state/document?${qs}`,
        { signal }
      );
      return response.data;
    },
    enabled:
      (options.enabled ?? true) && !!pipelineId && !!address.name && isAddressComplete(address),
    staleTime: 15 * 1000,
    retry: false,
  });
}

/**
 * Write `settings.state` to the stored definition.
 *
 * The caller passes the configuration to keep (the stored graph, serialized the
 * way the canvas saves it) with the new settings; the pipeline record is
 * refreshed afterwards, so the canvas's next Save carries the new state block.
 */
export function useSavePipelineStateSettings(pipelineId: string | undefined) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      configuration: Record<string, unknown>;
      state: PipelineStateSettingsRequest | null;
    }) => {
      const configuration = {
        ...input.configuration,
        settings: {
          ...((input.configuration.settings as Record<string, unknown> | undefined) ?? {}),
          state: input.state,
        },
      };
      const response = await api.patch<ApiResponse<unknown>>(
        `pipelines/${encodeURIComponent(pipelineId!)}`,
        { configuration }
      );
      return response.data;
    },
    onSuccess: () => {
      if (!pipelineId) return;
      queryClient.invalidateQueries({ queryKey: pipelineKeys.detail(pipelineId) });
    },
  });
}
