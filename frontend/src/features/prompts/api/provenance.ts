/**
 * Prompt provenance reads — the two ways to see the prompt behind a value.
 *
 * A produced metadata value records which prompt, which version and which
 * invocation made it. That answers "which prompt", not "what did it say", and the
 * difference matters: an alias moves, slots are filled from the asset at run time,
 * and PII policy can remove some of them.
 *
 * - `usePromptExecution` reads the **as-sent** prompt: the snapshot the Models
 *   Service stored when it invoked, post-redaction and hashed. This is the
 *   authoritative answer and it can expire — raw execution records are kept 90
 *   days, while the usage rollups built from them are not.
 * - `useRecompilePrompt` renders **what that version compiles to now**. Always
 *   available, never expires, and deliberately not the same thing: it cannot
 *   reproduce the run's slot values. Offered alongside so a reader whose
 *   execution record has aged out still has something true to look at, and so two
 *   people diagnosing a bad output can compare then against now.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiListResponse, ApiResponse } from '@/shared/api';
import type { NameRevision } from '@/shared/provenance/types';

/** One part of a compiled message. Media is identified, never fetchable. */
export interface CompiledPromptPart {
  type: string;
  text?: string;
  /** Object path only — the Models Service strips presigned query strings. */
  mediaUrl?: string;
  mediaType?: string;
  entityName?: string;
}

export interface CompiledPromptMessage {
  role: string;
  parts: CompiledPromptPart[];
}

/** One Pegasus segment definition as sent (the request under segment_definition_array). */
export interface SentSegmentDefinition {
  name: string;
  prompt?: string;
  /** Field name → {type, description, enum?, items?}, in the order sent. */
  fields?: Record<string, unknown>;
}

export interface CompiledPromptSnapshot {
  messages: CompiledPromptMessage[];
  /** Present when the request was the segment definitions and the messages were not sent. */
  segmentDefinitions?: SentSegmentDefinition[];
  estimatedTokens?: number;
  /** True when the stored text was clipped to fit the record. */
  truncated?: boolean;
  /** sha256 of the full prompt, so a clipped copy still identifies what ran. */
  hash?: string;
}

/** A raw prompt-execution record. */
export interface PromptExecution {
  executionId: string;
  promptId: string;
  promptVersion?: number | string;
  alias?: string;
  modelId?: string;
  modelProvider?: string;
  enforcementMode?: string;
  status?: string;
  /** Where the record came from: pipeline, ai_model_service, agent, test. */
  source?: string;
  latencyMs?: number;
  executedAt?: string;
  errorMessage?: string;
  pipelineExecutionId?: string;
  pipelineId?: string;
  nodeId?: string;
  usage?: { promptTokens?: number; completionTokens?: number; totalTokens?: number };
  compiledPrompt?: CompiledPromptSnapshot;
  /** Set when the payload was offloaded to S3: the list omits it, the by-id read inlines it. */
  payloadRef?: string | null;
  promptSlotNames?: string[];
  redactedSlots?: string[];
}

export const promptProvenanceKeys = {
  execution: (promptRef: string, executionId: string) =>
    ['prompts', promptRef, 'executions', executionId] as const,
  executionsForRun: (promptRef: string, pipelineExecutionId: string) =>
    ['prompts', promptRef, 'executions', 'run', pipelineExecutionId] as const,
  executions: (promptRef: string, pageSize: number) =>
    ['prompts', promptRef, 'executions', 'recent', pageSize] as const,
};

/**
 * The prompt's recent invocations, newest first.
 *
 * Raw records expire 90 days after the invocation while the rollups built from
 * them last 400, so this list can legitimately be empty for a period the usage
 * figures above it still report on. The log says so rather than reading as "this
 * prompt never ran".
 */
export function usePromptExecutions(promptRef?: string, pageSize = 50) {
  return useQuery({
    queryKey: promptProvenanceKeys.executions(promptRef ?? '', pageSize),
    queryFn: async () => {
      const query = new URLSearchParams({ pageSize: String(pageSize) });
      const response = await api.get<ApiListResponse<PromptExecution>>(
        `prompts/${encodeURIComponent(promptRef!)}/executions?${query.toString()}`
      );
      return response.data;
    },
    enabled: Boolean(promptRef),
    staleTime: 30 * 1000,
  });
}

/**
 * One execution by id — the as-sent prompt.
 *
 * `enabled` is false without both ids so a value written before invocation ids
 * were recorded (or by a non-prompt path) simply shows no as-sent view instead of
 * firing a request that cannot resolve.
 */
/**
 * The prompt's display-name timeline (`GET prompts/{ref}/name-history`).
 *
 * On demand only — opened from a provenance panel, never on a page load: a value's
 * stamp already carries the name as it was, and this is how a reader correlates
 * that with the prompt as it is called today.
 */
export function usePromptNameHistory(promptRef?: string, enabled = true) {
  return useQuery({
    queryKey: ['prompts', 'name-history', promptRef ?? ''],
    queryFn: async () => {
      const response = await api.get<ApiResponse<{ promptId: string; revisions: NameRevision[] }>>(
        `prompts/${encodeURIComponent(promptRef!)}/name-history`
      );
      return response.data;
    },
    enabled: Boolean(promptRef) && enabled,
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}

export function usePromptExecution(promptRef?: string, executionId?: string) {
  return useQuery({
    queryKey: promptProvenanceKeys.execution(promptRef ?? '', executionId ?? ''),
    queryFn: async () => {
      const response = await api.get<ApiResponse<PromptExecution>>(
        `prompts/${encodeURIComponent(promptRef!)}/executions/${encodeURIComponent(executionId!)}`
      );
      return response.data;
    },
    enabled: Boolean(promptRef && executionId),
    // An execution record is immutable once written.
    staleTime: Infinity,
    retry: false,
  });
}

/**
 * The invocations a pipeline run made against a prompt.
 *
 * The fallback for a value whose version predates `invocationId`: the metadata
 * version always records the pipeline execution, so the run's invocation can be
 * found by filtering on it server-side.
 */
export function usePromptExecutionsForRun(promptRef?: string, pipelineExecutionId?: string) {
  return useQuery({
    queryKey: promptProvenanceKeys.executionsForRun(promptRef ?? '', pipelineExecutionId ?? ''),
    queryFn: async () => {
      const query = new URLSearchParams({
        pipelineExecutionId: pipelineExecutionId!,
        pageSize: '20',
      });
      const response = await api.get<ApiListResponse<PromptExecution>>(
        `prompts/${encodeURIComponent(promptRef!)}/executions?${query.toString()}`
      );
      return response.data;
    },
    enabled: Boolean(promptRef && pipelineExecutionId),
    staleTime: Infinity,
    retry: false,
  });
}

export interface RecompiledPrompt {
  promptId: string;
  version: number;
  alias?: string | null;
  ir?: { messages?: CompiledPromptMessage[]; estimatedTokens?: number };
  outputContract?: Record<string, unknown> | null;
  resolvedOutputSchema?: Record<string, unknown> | null;
  awaitingBindings?: { slot?: string; name?: string }[];
}

/**
 * Recompile a specific version on demand.
 *
 * A mutation rather than a query because compiling is a POST that consumes
 * `prompts:execute` — it is an action the reader asks for, not something to fire
 * on render for every provenance line drawn.
 */
export function useRecompilePrompt(promptRef?: string) {
  return useMutation({
    mutationFn: async (vars: { version?: number; slots?: Record<string, unknown> }) => {
      const response = await api.post<ApiResponse<RecompiledPrompt>>(
        `prompts/${encodeURIComponent(promptRef!)}/compile`,
        { version: vars.version, slots: vars.slots ?? {} }
      );
      return response.data;
    },
  });
}
