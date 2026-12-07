/**
 * Draft snapshot + draft-test hooks (Test While You Build).
 *
 * `useCreateDraft` snapshots the current canvas into an immutable
 * `DRAFT#{draftId}` item — a separate identity space that never consumes the
 * version sequence.
 * `useTestDraft` starts an ephemeral test run from a draft,
 * optionally driven by a past execution's input **by reference**
 * (`sourceExecutionId` — the input blob itself never leaves the server).
 */

import { useMutation } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { PipelineConfiguration } from '@/features/pipelines/types';

// Types

export interface DraftSnapshot {
  draftId: string;
  pipelineId: string;
  pipelineDigest: string;
  createdAt: string;
}

export interface TestDraftInput {
  draftId: string;
  /** Ad-hoc JSON payload (ignored when sourceExecutionId is provided). */
  testPayload?: Record<string, unknown>;
  /** Past-input testing by reference. */
  sourceExecutionId?: string;
  startFrom?: string;
  stopAt?: string;
  timeoutSeconds?: number;
}

export interface TestDraftResponse {
  status: string;
  executionArn: string;
  testExecutionId: string;
  draftId?: string;
  testStartedAt?: string;
}

// Mutations

/** Snapshot the current canvas state into an immutable draft. */
export function useCreateDraft(pipelineId: string) {
  return useMutation({
    mutationFn: async (configuration?: PipelineConfiguration) => {
      const response = await api.post<ApiResponse<DraftSnapshot>>(
        `pipelines/${encodeURIComponent(pipelineId)}/drafts`,
        configuration ? { configuration } : {}
      );
      return response.data as DraftSnapshot;
    },
  });
}

/** Start an ephemeral test run from a draft snapshot. */
export function useTestDraft(pipelineId: string) {
  return useMutation({
    mutationFn: async (input: TestDraftInput) => {
      const body: Record<string, unknown> = {
        test_payload: input.testPayload ?? {},
        source_execution_id: input.sourceExecutionId ?? null,
        start_from: input.startFrom ?? null,
        stop_at: input.stopAt ?? null,
        timeout_seconds: input.timeoutSeconds ?? 600,
      };
      const response = await api.post<ApiResponse<TestDraftResponse>>(
        `pipelines/${encodeURIComponent(pipelineId)}/drafts/${encodeURIComponent(
          input.draftId
        )}/test`,
        body
      );
      return response.data as TestDraftResponse;
    },
  });
}
