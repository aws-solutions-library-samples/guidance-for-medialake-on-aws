/**
 * The chat's tool selection (`ToolSelection`).
 * PUT sends If-Match with the current configurationVersion; a 409
 * SELECTION_CONFLICT carries the latest selection in `error.details.current`.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';
import { useIsLocalOnly } from '../store';
import { chatOptionsKey } from './useChatOptions';
import type { ChatServer, ToolSelection } from './toolSelection';

export const toolSelectionKey = (sessionId: string) =>
  ['agents', 'sessions', sessionId, 'tool-selection'] as const;

export function useToolSelection(sessionId: string | null) {
  const local = useIsLocalOnly(sessionId);
  return useQuery({
    queryKey: toolSelectionKey(sessionId ?? ''),
    queryFn: async () =>
      (
        await api.get<{ data: ToolSelection }>(
          `agents/sessions/${encodeURIComponent(sessionId!)}/tool-selection`
        )
      ).data,
    enabled: !!sessionId && !local,
    staleTime: 30_000,
  });
}

export function useChatServers(sessionId: string | null) {
  const local = useIsLocalOnly(sessionId);
  return useQuery({
    queryKey: chatOptionsKey(sessionId ?? ''),
    queryFn: async () =>
      (
        await api.get<{ data: { servers?: ChatServer[] } }>(
          `agents/sessions/${encodeURIComponent(sessionId!)}/options`
        )
      ).data,
    enabled: !!sessionId && !local,
    staleTime: 60_000,
    select: (o: { servers?: ChatServer[] }) => o.servers ?? [],
  });
}

/**
 * Save a selection. With ``optimistic`` the server list shows the change at once
 * and is put back if the save fails. The list is then reloaded in the background:
 * the caller waits for the save only, not for the reload.
 */
export function useSaveToolSelection(sessionId: string | null) {
  const queryClient = useQueryClient();
  return async (next: ToolSelection, optimistic?: ChatServer[]): Promise<ToolSelection> => {
    const optionsKey = chatOptionsKey(sessionId!);
    const before = queryClient.getQueryData<{ servers?: ChatServer[] }>(optionsKey);
    if (optimistic && before) {
      await queryClient.cancelQueries({ queryKey: optionsKey });
      queryClient.setQueryData(optionsKey, { ...before, servers: optimistic });
    }
    const { configurationVersion, ...body } = next;
    let saved: ToolSelection;
    try {
      saved = (
        await api.put<{ data: ToolSelection }>(
          `agents/sessions/${encodeURIComponent(sessionId!)}/tool-selection`,
          body,
          { headers: { 'If-Match': String(configurationVersion) } }
        )
      ).data;
    } catch (error) {
      if (optimistic && before) queryClient.setQueryData(optionsKey, before);
      throw error;
    }
    queryClient.setQueryData(toolSelectionKey(sessionId!), saved);
    void queryClient.invalidateQueries({ queryKey: optionsKey });
    return saved;
  };
}
