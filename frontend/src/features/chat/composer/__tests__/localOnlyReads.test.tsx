/**
 * A launch's new conversation exists in the page only until its first send. The composer's reads
 * about a conversation (model choices, the chat's model, tool selection) ask the server, which
 * has no such conversation and would answer 404 again and again. They wait for the first send.
 */
import { describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const get = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({
  api: { get, put: vi.fn() },
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({ i18n: { t: (key: string) => key } }));
vi.mock('../../api/sessionsClient', () => ({
  ensureServerSession: vi.fn().mockResolvedValue(undefined),
}));

import { getChatState } from '../../store/chatStore';
import { useChatOptions, useSessionModel } from '../useChatOptions';
import { useChatServers, useToolSelection } from '../useToolSelection';

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    {children}
  </QueryClientProvider>
);

describe('composer reads for a conversation that is local only', () => {
  it('make no server call until the first send, then read', async () => {
    get.mockResolvedValue({ data: {} });
    const id = getChatState().actions.openLaunchConversation();
    const { rerender } = renderHook(
      () => [useChatOptions(id), useSessionModel(id), useToolSelection(id), useChatServers(id)],
      { wrapper }
    );
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(get).not.toHaveBeenCalled();

    await act(async () => {
      await getChatState().actions.ensureSessionOnServer(id);
    });
    rerender();
    await waitFor(() => expect(get).toHaveBeenCalled());
    expect(get.mock.calls.every((c) => String(c[0]).includes(id))).toBe(true);
  });

  it('still read for a conversation that is on the server', async () => {
    get.mockReset();
    get.mockResolvedValue({ data: {} });
    renderHook(() => useChatOptions('on-server'), { wrapper });
    await waitFor(() => expect(get).toHaveBeenCalledWith('agents/sessions/on-server/options'));
  });
});
