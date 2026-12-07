/**
 * previewApi — execution-scoped node preview delivery.
 *
 * Fetches a node's output preview through the authorized execution-scoped path:
 * GET /pipelines/{id}/executions/{execId}/nodes/{instanceId}/preview
 *
 * The API returns short-lived signed URLs (media) or inline payloads
 * (text/structured) — never public URLs. A missing/expired artifact comes
 * back as the distinct `state: "unavailable"` the UI renders honestly.
 */

import { useQuery } from '@tanstack/react-query';
import { api } from '@/shared/api';
import type { ApiResponse } from '@/shared/api';
import type { PreviewType } from '../components/NodeOutputPreview';

export interface NodePreviewResponse {
  executionId: string;
  instanceId: string;
  /** 'ready' when servable; 'unavailable' = missing/retention-expired. */
  state: 'ready' | 'unavailable';
  previewType: PreviewType;
  /** Short-lived signed URL (media / oversize structured). */
  url?: string;
  /** TTL of the signed URL in seconds. */
  expiresIn?: number;
  /** Inline text snippet (text previews). */
  text?: string;
  /** Inline structured output (small JSON payloads). */
  output?: Record<string, unknown>;
}

/**
 * Fetch a node's execution-scoped output preview.
 *
 * `staleTime` stays under the signed-URL TTL (5 min server-side) so a
 * rendered <img>/<video> never holds an expired URL for long.
 */
export function useNodePreview(
  pipelineId: string | undefined,
  executionId: string | undefined,
  instanceId: string | undefined,
  previewType: PreviewType,
  enabled = true
) {
  return useQuery({
    queryKey: [
      'pipelines',
      pipelineId,
      'executions',
      executionId,
      'preview',
      instanceId,
      previewType,
    ],
    queryFn: async () => {
      const response = await api.get<ApiResponse<NodePreviewResponse>>(
        `pipelines/${pipelineId}/executions/${executionId}/nodes/${instanceId}/preview?type=${previewType}`
      );
      return response.data;
    },
    enabled: enabled && !!pipelineId && !!executionId && !!instanceId,
    staleTime: 4 * 60 * 1000, // < 5 min signed-URL TTL
    retry: 1,
  });
}
