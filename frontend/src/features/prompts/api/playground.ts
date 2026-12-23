/**
 * Playground calls into the Models service: the fit verdict per model,
 * the cost estimate, a run (inline or queued), the job read, and the save of a
 * generated result as an asset. Prompt Runs are authorized on `prompts:execute`;
 * the Models service carries the person's identity to the Prompt Service.
 *
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type { PromptReference } from '../types';

/** A model as the Models API addresses it. */
export type ModelReference = { aliasId: string } | { providerId: string; providerModelId: string };

/** A `prompt_service` reference as every Models request carries it. */
export interface PromptServiceRef {
  type: 'prompt_service';
  promptRef: { promptId: string } & PromptReference & { draft?: boolean };
  variables: Record<string, unknown>;
}

export function promptServiceRef(
  promptId: string,
  reference: PromptReference | undefined,
  draft: boolean,
  variables: Record<string, unknown>
): PromptServiceRef {
  return {
    type: 'prompt_service',
    promptRef: { promptId, ...(draft ? { draft: true } : (reference ?? {})) },
    variables,
  };
}

export type FitVerdict = 'works' | 'works_with_adaptations' | 'cannot_run';

export interface FitResponse {
  verdict: FitVerdict;
  reason?: string;
  adaptations: { kind: string; message: string; field?: string; shown: boolean }[];
  warnings: { code?: string; message: string }[];
  droppedSettings: string[];
  model: { providerId: string; providerModelId: string; aliasId?: string };
}

export function useFit(
  prompt: PromptServiceRef | null,
  model: ModelReference | null,
  enabled = true
) {
  return useQuery({
    queryKey: ['prompts', 'playground', 'fit', prompt, model],
    queryFn: async () => {
      const response = await api.post<ApiResponse<FitResponse>>('models/fit', { prompt, model });
      return response.data;
    },
    enabled: enabled && Boolean(prompt && model),
    staleTime: 60 * 1000,
    retry: false,
  });
}

export interface EstimateResponse {
  cost: { totalCost: number | null; currency: string };
  usage: Record<string, number>;
  passCount: number;
}

export function useEstimate(
  prompt: PromptServiceRef | null,
  model: ModelReference | null,
  enabled = true
) {
  return useQuery({
    queryKey: ['prompts', 'playground', 'estimate', prompt, model],
    queryFn: async () => {
      const response = await api.post<ApiResponse<EstimateResponse>>('models/estimate', {
        prompt,
        model,
      });
      return response.data;
    },
    enabled: enabled && Boolean(prompt && model),
    staleTime: 60 * 1000,
    retry: false,
  });
}

export interface RunInput {
  prompt: PromptServiceRef;
  model: ModelReference;
  /** `text`/`json` run through `/invoke`; generation through `/generate/{kind}`. */
  produces: 'text' | 'json' | 'image' | 'video' | 'audio';
  segmentation: boolean;
  /** Queue the run instead of waiting inline (slow models, segmentation). */
  async?: boolean;
  variables: Record<string, unknown>;
}

export interface RunOutcome {
  /** Present when the run was queued. */
  jobId?: string;
  status?: string;
  /** Present when the run answered inline. */
  result?: Record<string, unknown>;
}

export function useRunPrompt() {
  return useMutation({
    mutationFn: async (input: RunInput): Promise<RunOutcome> => {
      const metadata = { source: 'playground' };
      if (input.produces === 'image' || input.produces === 'video' || input.produces === 'audio') {
        const response = await api.post<ApiResponse<Record<string, unknown>>>(
          `models/generate/${input.produces}`,
          { model: input.model, prompt: input.prompt, input: {}, metadata, waitSeconds: 25 }
        );
        const data = response.data;
        return data.jobId
          ? { jobId: String(data.jobId), status: String(data.status ?? 'queued'), result: data }
          : { result: data };
      }
      const response = await api.post<ApiResponse<Record<string, unknown>>>(
        `models/invoke${input.async || input.segmentation ? '?async=true' : ''}`,
        {
          model: input.model,
          prompt: input.prompt,
          ...(input.segmentation ? { mode: 'video-analyze' } : {}),
          input: {},
          metadata,
        }
      );
      const data = response.data;
      return data.jobId
        ? { jobId: String(data.jobId), status: String(data.status ?? 'queued') }
        : { result: data };
    },
  });
}

export interface JobView {
  jobId: string;
  status: 'queued' | 'processing' | 'succeeded' | 'failed' | 'cancelled' | string;
  result?: Record<string, unknown> | null;
  mediaOutputs?: Record<string, unknown>[] | null;
  usage?: Record<string, number> | null;
  cost?: { totalCost: number | null; currency: string } | null;
  error?: { code: string; message: string } | null;
}

const TERMINAL = new Set(['succeeded', 'failed', 'cancelled', 'completed']);

export function useJob(jobId: string | undefined) {
  return useQuery({
    queryKey: ['prompts', 'playground', 'job', jobId],
    queryFn: async () => {
      const response = await api.get<ApiResponse<JobView>>(`models/jobs/${jobId}`);
      return response.data;
    },
    enabled: Boolean(jobId),
    refetchInterval: (query) =>
      query.state.data && TERMINAL.has(query.state.data.status) ? false : 3000,
  });
}

/** Save a generated result as a new asset through the existing route. */
export function useSaveGenerated() {
  return useMutation({
    mutationFn: async (jobId: string) => {
      const response = await api.post<ApiResponse<{ saved?: { rootId?: string; key?: string }[] }>>(
        `models/jobs/${jobId}/save`,
        { intent: 'new_asset', owner: 'shared' }
      );
      return response.data;
    },
  });
}

/** The tenant's prepared-resource status for a library collection. */
export interface LibraryStatus {
  collectionId: string;
  resources: {
    providerId: string;
    status: 'preparing' | 'ready' | 'failed' | 'stale';
    resourceId?: string | null;
    attached: boolean;
    error?: string | null;
  }[];
}

export function useLibraryStatus(collectionId: string | undefined) {
  return useQuery({
    queryKey: ['models', 'libraries', collectionId],
    queryFn: async () => {
      const response = await api.get<ApiResponse<LibraryStatus>>(
        `models/libraries/${collectionId}`
      );
      return response.data;
    },
    enabled: Boolean(collectionId),
    staleTime: 15 * 1000,
  });
}

export function usePrepareLibrary() {
  return useMutation({
    mutationFn: async (input: { collectionId: string; providerId: string }) => {
      const response = await api.post<ApiResponse<LibraryStatus['resources'][number]>>(
        `models/libraries/${input.collectionId}/prepare`,
        { providerId: input.providerId }
      );
      return response.data;
    },
  });
}
