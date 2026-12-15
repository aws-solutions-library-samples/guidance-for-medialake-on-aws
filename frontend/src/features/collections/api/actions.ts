/** Run a type action (`POST collections/{id}/actions/{actionId}/run`). */

import { useMutation } from '@tanstack/react-query';
import type { ApiError } from '@/shared/api';
import type { RunActionInput, RunActionResult } from '../types';
import { sendData } from './http';

export function useRunCollectionAction() {
  return useMutation<
    RunActionResult,
    ApiError,
    { collectionId: string; actionId: string; data?: RunActionInput }
  >({
    mutationFn: ({ collectionId, actionId, data }) =>
      sendData<RunActionResult>(
        'post',
        `collections/${collectionId}/actions/${encodeURIComponent(actionId)}/run`,
        data ?? {}
      ),
  });
}
