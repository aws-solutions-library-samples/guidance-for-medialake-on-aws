/**
 * Upscale hooks: `POST /models/upscale` (a job: 202 + jobId) and the job poll.
 */

import { useMutation, useQuery } from '@tanstack/react-query';
import { api, type ApiResponse } from '@/shared/api';
import type { UpscaleInput, UpscaleJob, UpscaleSubmitted } from '../types';

/** How often a running job is re-read. A clip is minutes of GPU time. */
export const UPSCALE_POLL_MS = 4000;

export function buildUpscaleBody(input: UpscaleInput) {
  const ref = { kind: 'asset', assetId: input.assetId };
  return {
    model: {
      providerId: input.providerId,
      providerModelId: input.providerModelId,
      ...(input.region ? { region: input.region } : {}),
    },
    input: {
      task: input.task,
      ...(input.task === 'video-upscale' ? { video: ref } : { image: ref }),
      options: input.options,
    },
  };
}

export function useSubmitUpscale() {
  return useMutation<UpscaleSubmitted, Error, UpscaleInput>({
    mutationFn: async (input) => {
      const response = await api.post<ApiResponse<UpscaleSubmitted>>(
        'models/upscale',
        buildUpscaleBody(input)
      );
      return response.data;
    },
  });
}

/** Polls `GET /models/jobs/{jobId}` until the job is succeeded or failed. */
export function useUpscaleJob(jobId: string | null) {
  return useQuery<UpscaleJob>({
    queryKey: ['models', 'upscale-job', jobId],
    queryFn: async () => {
      const response = await api.get<ApiResponse<UpscaleJob>>(`models/jobs/${jobId}`);
      return response.data;
    },
    enabled: !!jobId,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === 'succeeded' || status === 'failed' ? false : UPSCALE_POLL_MS;
    },
  });
}
