/**
 * Prompt Service v3 — React Query hooks.
 *
 * Catalog CRUD is generated via {@link createResourceHooks}; everything else (draft
 * editing, versions and the publish preview, labels, compile, bindings, export and
 * import, usage) uses explicit `useMutation`/`useQuery` calls against the routes in
 * `backend/src/prompts/api/routes`.
 *
 * All paths are written WITHOUT a leading slash (Ky `prefixUrl`).
 *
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
  type ApiItemsResponse,
  type ApiResponse,
} from '@/shared/api';
import { logger } from '@/utils/logger';
import type {
  BindingValidation,
  CompileInput,
  CompileResult,
  CreatePromptInput,
  DraftValidation,
  LabelsResult,
  ModelRef,
  Prompt,
  PromptBinding,
  PromptContent,
  PromptDraft,
  PromptFilters,
  PromptReference,
  PromptUsage,
  PromptVersion,
  PublishInput,
  PublishPreview,
  SaveDraftResult,
  UpdatePromptInput,
  UsagePeriod,
} from '../types';

// ─── Query keys ───────────────────────────────────────────────────────

export const promptKeys = createQueryKeys<PromptFilters>('prompts');

export const promptDraftKeys = {
  all: ['prompts', 'draft'] as const,
  detail: (id: string) => [...promptDraftKeys.all, id] as const,
};

export const promptVersionKeys = {
  all: ['prompts', 'versions'] as const,
  list: (id: string) => [...promptVersionKeys.all, 'list', id] as const,
  detail: (id: string, version: string) =>
    [...promptVersionKeys.all, 'detail', id, version] as const,
};

export const promptLabelKeys = {
  all: ['prompts', 'labels'] as const,
  list: (id: string) => [...promptLabelKeys.all, 'list', id] as const,
};

export const promptBindingKeys = {
  all: ['prompts', 'bindings'] as const,
  list: (id: string) => [...promptBindingKeys.all, 'list', id] as const,
};

export const promptUsageKeys = {
  all: ['prompts', 'usage'] as const,
  period: (id: string, period: string) => [...promptUsageKeys.all, id, period] as const,
};

function invalidatePrompt(queryClient: ReturnType<typeof useQueryClient>, promptId: string) {
  queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
  queryClient.invalidateQueries({ queryKey: promptVersionKeys.list(promptId) });
  queryClient.invalidateQueries({ queryKey: promptLabelKeys.list(promptId) });
  queryClient.invalidateQueries({ queryKey: promptDraftKeys.detail(promptId) });
}

// ─── Catalog CRUD (factory) ───────────────────────────────────────────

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
/** Single prompt detail (id or slug). */
export const usePrompt = hooks.useDetail;
/** PATCH catalog metadata (`mutate({ id, data })`). */
export const useUpdatePrompt = hooks.useUpdate;
/** Create; the factory inserts the returned prompt into the list caches. */
export const useCreatePrompt = hooks.useCreate;

/** Archive (`POST /prompts/{id}/archive`); recoverable until the purge window ends. */
export function useArchivePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (promptId: string) => {
      const response = await api.post<ApiResponse<Prompt>>(`prompts/${promptId}/archive`);
      return response.data;
    },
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
      scheduleListReconcile(queryClient, promptKeys.lists());
    },
  });
}

export function useRestorePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (promptId: string) => {
      const response = await api.post<ApiResponse<Prompt>>(`prompts/${promptId}/restore`);
      return response.data;
    },
    onSuccess: (_data, promptId) => {
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
      scheduleListReconcile(queryClient, promptKeys.lists());
    },
  });
}

export function useDuplicatePrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { promptId: string; name: string; version?: string }) => {
      const response = await api.post<ApiResponse<Prompt>>(`prompts/${input.promptId}/duplicate`, {
        name: input.name,
        ...(input.version ? { version: input.version } : {}),
      });
      return response.data;
    },
    onSuccess: () => scheduleListReconcile(queryClient, promptKeys.lists()),
  });
}

// ─── Draft ────────────────────────────────────────────────────────────

export function useDraft(promptId?: string) {
  return useQuery({
    queryKey: promptDraftKeys.detail(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptDraft>>(`prompts/${promptId}/draft`);
      return response.data;
    },
    enabled: Boolean(promptId),
    staleTime: 10 * 1000,
  });
}

/** `PUT /prompts/{id}/draft` — a full replace; answers the draft plus validation. */
export function useSaveDraft(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (content: PromptContent) => {
      const response = await api.put<ApiResponse<SaveDraftResult>>(
        `prompts/${promptId}/draft`,
        content
      );
      return response.data;
    },
    onSuccess: (result) => {
      queryClient.setQueryData(promptDraftKeys.detail(promptId), result.draft);
      queryClient.invalidateQueries({ queryKey: promptKeys.detail(promptId) });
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
  });
}

/** Preview compile of the draft (no model call). */
export function useCompileDraft(promptId: string) {
  return useMutation({
    mutationFn: async (variables: Record<string, unknown>) => {
      const response = await api.post<ApiResponse<CompileResult>>(
        `prompts/${promptId}/draft/compile`,
        { variables }
      );
      return response.data;
    },
  });
}

// ─── Versions, publish, labels ────────────────────────────────────────

export function useVersions(promptId?: string) {
  return useQuery({
    queryKey: promptVersionKeys.list(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<PromptVersion>>(
        `prompts/${promptId}/versions`
      );
      return response.data.items;
    },
    enabled: Boolean(promptId),
    staleTime: 30 * 1000,
  });
}

export function useVersion(promptId?: string, version?: string) {
  return useQuery({
    queryKey: promptVersionKeys.detail(promptId ?? '', version ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptVersion>>(
        `prompts/${promptId}/versions/${version}`
      );
      return response.data;
    },
    enabled: Boolean(promptId && version),
    staleTime: 5 * 60 * 1000,
  });
}

/** The computed bump, signature diff and bindings left behind. */
export function usePublishPreview(promptId: string) {
  return useMutation({
    mutationFn: async () => {
      const response = await api.post<ApiResponse<PublishPreview>>(
        `prompts/${promptId}/versions/preview`
      );
      return response.data;
    },
  });
}

export function usePublishVersion(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: PublishInput) => {
      const response = await api.post<ApiResponse<PromptVersion>>(`prompts/${promptId}/versions`, {
        releaseNotes: input.releaseNotes ?? '',
        ...(input.bump ? { bump: input.bump } : {}),
        moveLabels: input.moveLabels ?? [],
      });
      return response.data;
    },
    onSuccess: () => {
      invalidatePrompt(queryClient, promptId);
      scheduleListReconcile(queryClient, promptKeys.lists());
    },
  });
}

export function useLabels(promptId?: string) {
  return useQuery({
    queryKey: promptLabelKeys.list(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<LabelsResult>>(`prompts/${promptId}/labels`);
      return response.data.labels;
    },
    enabled: Boolean(promptId),
    staleTime: 30 * 1000,
  });
}

/** Move (or create) a label; `confirm` acknowledges bindings on it. */
export function useSetLabel(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { label: string; version: string; confirm?: boolean }) => {
      const response = await api.put<ApiResponse<LabelsResult>>(
        `prompts/${promptId}/labels/${encodeURIComponent(input.label)}`,
        { version: input.version, confirm: input.confirm ?? false }
      );
      return response.data;
    },
    onSuccess: () => invalidatePrompt(queryClient, promptId),
  });
}

export function useDeleteLabel(promptId: string) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (label: string) => {
      await api.delete(`prompts/${promptId}/labels/${encodeURIComponent(label)}`);
    },
    onSuccess: () => invalidatePrompt(queryClient, promptId),
  });
}

// ─── Bindings ─────────────────────────────────────────────────────────

export function useBindings(promptId?: string) {
  return useQuery({
    queryKey: promptBindingKeys.list(promptId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiItemsResponse<PromptBinding>>(
        `prompts/${promptId}/bindings`
      );
      return response.data.items;
    },
    enabled: Boolean(promptId),
    staleTime: 30 * 1000,
  });
}

/**
 * Validate a node's binding against a published reference: names only, with
 * the node's model so the fit is checked too. Used by the canvas field.
 */
export function useValidateBindings(
  promptId: string | undefined,
  variableNames: string[],
  reference: PromptReference | undefined,
  model?: ModelRef | null
) {
  const refKey = JSON.stringify(reference ?? {});
  const modelKey = JSON.stringify(model ?? null);
  return useQuery({
    queryKey: ['prompts', 'bindings', 'validate', promptId ?? '', refKey, variableNames, modelKey],
    // The variable names are part of the key, so filling the first variable (or clearing one)
    // starts a NEW query with no data of its own. Without a placeholder the declaration drops to
    // `undefined` for the length of that request, the form unmounts every row and mounts fresh
    // inputs when the answer arrives, and the author loses the rest of what they were typing.
    // The previous answer is kept only while the prompt, its reference and the model are
    // unchanged: a different prompt must not show the old one's variables.
    placeholderData: (previous, previousQuery) =>
      previous !== undefined &&
      previousQuery?.queryKey[3] === (promptId ?? '') &&
      previousQuery?.queryKey[4] === refKey &&
      previousQuery?.queryKey[6] === modelKey
        ? previous
        : undefined,
    queryFn: async () => {
      const response = await api.post<ApiResponse<BindingValidation>>(
        `prompts/${promptId}/bindings/validate`,
        {
          ...(reference ?? {}),
          variableNames,
          ...(model ? { model } : {}),
        }
      );
      return response.data;
    },
    enabled: Boolean(promptId),
    staleTime: 30 * 1000,
  });
}

// ─── Compile ──────────────────────────────────────────────────────────

/** `POST /prompts/{ref}/compile` — a published reference or the draft. */
export function useCompilePrompt(promptId: string) {
  return useMutation({
    mutationFn: async (input: CompileInput) => {
      const response = await api.post<ApiResponse<CompileResult>>(`prompts/${promptId}/compile`, {
        ...(input.reference ?? {}),
        ...(input.draft ? { draft: true } : {}),
        variables: input.variables ?? {},
      });
      return response.data;
    },
  });
}

// ─── Export / import ──────────────────────────────────────────────────

/** The prompt as YAML in the template `body.yaml` shape (`?version=` or the draft). */
export async function exportPromptYaml(promptId: string, version?: string): Promise<string> {
  const response = await api
    .raw()
    .get(`prompts/${promptId}/export${version ? `?version=${encodeURIComponent(version)}` : ''}`);
  return response.text();
}

export function useImportPrompt() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (yamlText: string) => {
      const response = await api
        .raw()
        .post('prompts/import', { body: yamlText, headers: { 'Content-Type': 'application/yaml' } })
        .json<ApiResponse<Prompt>>();
      return response.data;
    },
    onSuccess: () => scheduleListReconcile(queryClient, promptKeys.lists()),
  });
}

// ─── Usage ────────────────────────────────────────────────────────────

export function useUsage(promptId?: string, period: UsagePeriod = '7d') {
  return useQuery({
    queryKey: promptUsageKeys.period(promptId ?? '', period),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptUsage>>(`prompts/${promptId}/usage`, {
        searchParams: { period },
      });
      return response.data;
    },
    enabled: Boolean(promptId),
    staleTime: 60 * 1000,
  });
}
