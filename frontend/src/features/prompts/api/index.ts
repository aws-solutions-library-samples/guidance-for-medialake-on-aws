/**
 * Prompt Service v2 — React Query hooks.
 *
 * Catalog CRUD is generated via {@link createResourceHooks}; everything else
 * (draft editing with optimistic locking, versions, aliases, compile preview,
 * usage) uses explicit `useMutation`/`useQuery` calls.
 *
 * All paths are written WITHOUT a leading slash (Ky `prefixUrl`).
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  api,
  createQueryKeys,
  createResourceHooks,
  removeEntityFromLists,
  restoreLists,
  scheduleListReconcile,
  snapshotLists,
  type ApiResponse,
  type ApiItemsResponse,
} from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  AliasMutationResult,
  BindingValidation,
  CompileInput,
  CompileResult,
  CreatePromptInput,
  DraftContentInput,
  DraftValidation,
  Prompt,
  PromptDraft,
  PromptFilters,
  PromptUsage,
  PromptVersion,
  SaveDraftResult,
  UpdatePromptInput,
  UsagePeriod,
} from '../types';

// Query keys

export const promptKeys = createQueryKeys<PromptFilters>('prompts');

export const promptDraftKeys = {
  all: ['prompts', 'draft'] as const,
  detail: (id: string) => [...promptDraftKeys.all, id] as const,
};

export const promptVersionKeys = {
  all: ['prompts', 'versions'] as const,
  list: (id: string) => [...promptVersionKeys.all, 'list', id] as const,
  detail: (id: string, version: number) =>
    [...promptVersionKeys.all, 'detail', id, version] as const,
};

export const promptAliasKeys = {
  all: ['prompts', 'aliases'] as const,
  list: (id: string) => [...promptAliasKeys.all, 'list', id] as const,
};

export const promptUsageKeys = {
  all: ['prompts', 'usage'] as const,
  period: (id: string, period: string) => [...promptUsageKeys.all, id, period] as const,
};

// Catalog CRUD (factory)

const hooks = createResourceHooks<Prompt, CreatePromptInput, UpdatePromptInput, PromptFilters>({
  name: 'Prompt',
  basePath: 'prompts',
  keys: promptKeys,
  keyField: 'promptId',
  staleTime: 30 * 1000,
});

/** Non-paginated list (returns `Prompt[]`). */
export const usePrompts = hooks.useList;
/** Cursor/infinite list — feed to the data grid's server adapter. */
export const usePromptsInfinite = hooks.useInfiniteList;
/** Single prompt detail. */
export const usePrompt = hooks.useDetail;
/** PATCH catalog metadata (`mutate({ id, data })`). */
export const useUpdatePrompt = hooks.useUpdate;

/**
 * Create a prompt. Routes through the factory's `useCreate`, which optimistically
 * inserts the authoritative (POST-returned) prompt into the catalog list caches
 * (flat + infinite) and reconciles with the server after the projection SLA — so
 * a newly created prompt appears in the catalog immediately instead of missing
 * for ~1-2s while OpenSearch projects it.
 */
export const useCreatePrompt = hooks.useCreate;

/** Soft-archive a prompt (`DELETE /prompts/{id}` returns the archived prompt). */
export function useArchivePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (promptId: string) => {
      const response = await api.delete<ApiResponse<Prompt>>(`prompts/${promptId}`);
      return response.data;
    },
    // Optimistically drop the row from the catalog lists (flat + infinite) so it
    // disappears immediately, with rollback on failure.
    onMutate: async (promptId: string) => {
      await queryClient.cancelQueries({ queryKey: promptKeys.lists() });
      const previousLists = snapshotLists(queryClient, promptKeys.lists());
      removeEntityFromLists<Prompt>(queryClient, promptKeys.lists(), promptId, 'promptId');
      return { previousLists };
    },
    onError: (error: Error, _promptId, context) => {
      restoreLists(queryClient, context?.previousLists);
      logger.error('[Prompt] Archive failed', { message: error.message });
    },
    onSuccess: (_data, promptId) => {
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
      // Reconcile after the projection SLA rather than invalidating immediately
      // (an immediate refetch could resurrect the just-archived row for ~1-2s).
      scheduleListReconcile(queryClient, promptKeys.lists());
    },
  });
}

/** Restore an archived prompt. */
export function useRestorePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (promptId: string) => {
      const response = await api.post<ApiResponse<Prompt>>(`prompts/${promptId}/restore`);
      return response.data;
    },
    onSuccess: (_data, promptId) => {
      queryClient.invalidateQueries({ queryKey: promptKeys.lists() });
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Restore failed', { message: error.message });
    },
  });
}

/** Duplicate a prompt into a new draft-only prompt. */
export function useDuplicatePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ promptId, name }: { promptId: string; name: string }) => {
      const response = await api.post<ApiResponse<Prompt>>(`prompts/${promptId}/duplicate`, {
        name,
      });
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: promptKeys.lists() });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Duplicate failed', { message: error.message });
    },
  });
}

// Draft

export function useDraft(promptId?: string) {
  return useQuery({
    queryKey: promptDraftKeys.detail(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptDraft>>(`prompts/${promptId}/draft`);
      return response.data;
    },
    enabled: !!promptId,
    staleTime: 10 * 1000,
  });
}

/**
 * Replace the draft content. Sends the last-seen `updatedAt` in the
 * `If-Unmodified-Since-Version` header for optimistic locking; a stale write
 * yields a `409 PROMPTS-009` from the backend.
 *
 * The body is a full replace of every writable field. `capabilityRequirements` is
 * the sole exception — it is derived from the content server-side and the request
 * schema forbids unknown keys, so sending it back would be a 422.
 */
export function useSaveDraft(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      content,
      expectedUpdatedAt,
    }: {
      content: DraftContentInput;
      expectedUpdatedAt?: string;
    }) => {
      const response = await api.put<ApiResponse<SaveDraftResult>>(
        `prompts/${promptId}/draft`,
        content,
        expectedUpdatedAt
          ? { headers: { 'If-Unmodified-Since-Version': expectedUpdatedAt } }
          : undefined
      );
      return response.data;
    },
    onSuccess: (result) => {
      // Refresh the draft cache so the next save sees the new `updatedAt`.
      queryClient.setQueryData(promptDraftKeys.detail(promptId), result.draft);
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
      // For a never-published prompt the catalog row's category/modality/
      // capability facets track the draft, so the list is stale after a save.
      queryClient.invalidateQueries({ queryKey: promptKeys.lists() });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Save draft failed', { message: error.message });
    },
  });
}

export function useValidateDraft(promptId: string) {
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<ApiResponse<DraftValidation>>(
        `prompts/${promptId}/draft/validate`
      );
      return response.data;
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Validate draft failed', { message: error.message });
    },
  });
}

/**
 * Render the *unpublished* draft into IR. Unlike `/compile` this skips the
 * publish gates, so an author can see the output that explains why a gate would
 * fire rather than being blocked from seeing it.
 */
export function useCompileDraft(promptId: string) {
  return useMutation({
    mutationFn: async (input: Pick<CompileInput, 'slots' | 'history'>) => {
      const response = await api.post<ApiResponse<CompileResult>>(
        `prompts/${promptId}/draft/compile`,
        { slots: input.slots ?? {}, history: input.history ?? [] }
      );
      return response.data;
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Compile draft failed', { message: error.message });
    },
  });
}

// Versions

export function useVersions(promptId?: string) {
  return useQuery({
    queryKey: promptVersionKeys.list(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<PromptVersion>>(
        `prompts/${promptId}/versions`
      );
      return response.data.items;
    },
    enabled: !!promptId,
    staleTime: 30 * 1000,
  });
}

export function usePublishVersion(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (releaseNotes: string) => {
      const response = await api.post<ApiResponse<PromptVersion>>(`prompts/${promptId}/versions`, {
        releaseNotes,
      });
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: promptVersionKeys.list(promptId) });
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
      queryClient.invalidateQueries({ queryKey: promptDraftKeys.detail(promptId) });
      // Publish derives category/modalities/capabilities onto the catalog row, so
      // the list facets are stale too.
      queryClient.invalidateQueries({ queryKey: promptKeys.lists() });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Publish version failed', { message: error.message });
    },
  });
}

export function useDeprecateVersion(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ version, message }: { version: number; message: string }) => {
      const response = await api.post<ApiResponse<PromptVersion>>(
        `prompts/${promptId}/versions/${version}/deprecate`,
        { message }
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: promptVersionKeys.list(promptId) });
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Deprecate version failed', { message: error.message });
    },
  });
}

// Aliases

export function useAliases(promptId?: string) {
  return useQuery({
    queryKey: promptAliasKeys.list(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ aliases: Record<string, number> }>>(
        `prompts/${promptId}/aliases`
      );
      return response.data.aliases;
    },
    enabled: !!promptId,
    staleTime: 30 * 1000,
  });
}

export function useSetAlias(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ alias, version }: { alias: string; version: number }) => {
      const response = await api.put<ApiResponse<AliasMutationResult>>(
        `prompts/${promptId}/aliases/${alias}`,
        { version }
      );
      return response.data;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: promptAliasKeys.list(promptId) });
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Set alias failed', { message: error.message });
    },
  });
}

export function useDeleteAlias(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (alias: string) => {
      await api.delete(`prompts/${promptId}/aliases/${alias}`);
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: promptAliasKeys.list(promptId) });
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Delete alias failed', { message: error.message });
    },
  });
}

// Compile (published alias/version)

/**
 * Compile a published version. `slots` only — the request schema is strict, so a
 * `variables` key is a 422 naming the unknown field rather than a silently empty
 * render.
 */
export function useCompilePrompt(promptId: string) {
  return useMutation({
    mutationFn: async (input: CompileInput) => {
      const response = await api.post<ApiResponse<CompileResult>>(`prompts/${promptId}/compile`, {
        alias: input.alias,
        version: input.version,
        slots: input.slots ?? {},
        history: input.history ?? [],
      });
      return response.data;
    },
    onError: (error: Error) => {
      logger.error('[Prompt] Compile failed', { message: error.message });
    },
  });
}

/**
 * Validate a consumer's slot NAMES against a prompt, by id or slug, without
 * rendering. Used by the canvas to build a node's slot form from the prompt's
 * declaration and to show unknown/missing slots as the author types; pipelines
 * save runs the same check server-side and refuses a mismatch (PIPE_018–020).
 *
 * A query rather than a mutation: it is a pure read keyed on its inputs, so the
 * same prompt+slot set across several nodes is fetched once.
 *
 * The slot names are part of the key, so filling the first slot (or clearing
 * one) starts a NEW query with no data of its own. Without a placeholder the
 * declaration drops to `undefined` for the length of that request, the form
 * unmounts every slot row and mounts fresh inputs when the answer arrives: the
 * input being typed into is replaced after its first character and the rest of
 * the typing is lost. The previous answer is kept only while the prompt and
 * alias are unchanged — a different prompt must not show the old one's slots.
 */
export function useValidateBindings(
  promptRef: string | undefined,
  slotNames: string[],
  alias?: string | null
) {
  const key = [...slotNames].sort();
  const ref = promptRef ?? '';
  const aliasKey = alias ?? '';
  return useQuery({
    queryKey: ['prompts', 'bindings', ref, aliasKey, key],
    placeholderData: (previous, previousQuery) =>
      previous !== undefined &&
      previousQuery?.queryKey[2] === ref &&
      previousQuery?.queryKey[3] === aliasKey
        ? previous
        : undefined,
    queryFn: async () => {
      const response = await api.post<ApiResponse<BindingValidation>>(
        `prompts/${encodeURIComponent(ref)}/bindings/validate`,
        { alias: alias || undefined, slotNames: key }
      );
      return response.data;
    },
    enabled: Boolean(promptRef),
    staleTime: 30_000,
  });
}

// Usage

export function useUsage(promptId?: string, period: UsagePeriod = '7d') {
  return useQuery({
    queryKey: promptUsageKeys.period(promptId ?? '', period),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptUsage>>(`prompts/${promptId}/usage`, {
        searchParams: { period },
      });
      return response.data;
    },
    enabled: !!promptId,
    staleTime: 60 * 1000,
  });
}
