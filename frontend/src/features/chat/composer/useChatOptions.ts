/**
 * The composer's model choices (ChatOptions) and the model change
 * (PUT /agents/sessions/{id}/model). A 422 reverts the chip and refetches.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { useIsLocalOnly } from '../store';
import type { ChatModelOptions } from './modelLabel';

export const chatOptionsKey = (sessionId: string) =>
  ['agents', 'sessions', sessionId, 'options'] as const;
export const sessionKey = (sessionId: string) => ['agents', 'sessions', sessionId] as const;

export function useChatOptions(sessionId: string | null) {
  // A launch's new conversation has no server row yet, so these reads would answer 404.
  const local = useIsLocalOnly(sessionId);
  return useQuery({
    queryKey: chatOptionsKey(sessionId ?? ''),
    queryFn: async () =>
      (
        await api.get<{ data: ChatModelOptions }>(
          `agents/sessions/${encodeURIComponent(sessionId!)}/options`
        )
      ).data,
    enabled: !!sessionId && !local,
    staleTime: 60_000,
  });
}

export function useSessionModel(sessionId: string | null) {
  const local = useIsLocalOnly(sessionId);
  return useQuery({
    queryKey: sessionKey(sessionId ?? ''),
    queryFn: async () =>
      (
        await api.get<{ data: { selectedModelProfileId?: string | null } }>(
          `agents/sessions/${encodeURIComponent(sessionId!)}`
        )
      ).data,
    enabled: !!sessionId && !local,
    staleTime: 30_000,
    select: (s) => s.selectedModelProfileId ?? null,
  });
}

export function useSetModel(sessionId: string | null) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (vars: { modelProfileId: string; saveAsDefault: boolean }) =>
      api.put(`agents/sessions/${encodeURIComponent(sessionId!)}/model`, vars),
    onSuccess: () => {
      if (sessionId) void queryClient.invalidateQueries({ queryKey: sessionKey(sessionId) });
    },
    onError: () => {
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: chatOptionsKey(sessionId) });
        void queryClient.invalidateQueries({ queryKey: sessionKey(sessionId) });
      }
    },
  });
}
