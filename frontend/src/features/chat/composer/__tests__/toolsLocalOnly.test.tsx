/**
 * The Tools button for a conversation that exists in the page only (a launcher tile's new
 * conversation before its first send): nothing shows and nothing is asked of the server. A
 * Retry on a held-back query would run `refetch()` and answer 404 for it. After the first send
 * the button shows, with no reload.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: { get: (...a: unknown[]) => getMock(...a), put: vi.fn(), post: vi.fn(), delete: vi.fn() },
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({ useAgUiSubmitInterruptResponses: () => vi.fn() }));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));
vi.mock('@/i18n', () => ({
  i18n: { t: (k: string) => k },
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('../../api/sessionsClient', () => ({
  ensureServerSession: vi.fn().mockResolvedValue(undefined),
}));

import { ToolsButton, ToolsPicker } from '../ToolsPicker';
import { getChatState } from '../../store/chatStore';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

beforeEach(() => {
  // As the composer does at each send: a made conversation is not reused as the empty one.
  const left = getChatState().launchEmptyId;
  if (left) getChatState().actions.noteSent(left);
  getMock.mockReset();
  getMock.mockResolvedValue({ data: { servers: [] } });
});

describe('Tools for a page-only conversation', () => {
  it('shows no button and asks the server nothing, then shows it after the first send', async () => {
    const id = getChatState().actions.openLaunchConversation();
    wrap(<ToolsButton sessionId={id} />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(screen.queryByRole('button', { name: /Tools/ })).toBeNull();
    expect(getMock).not.toHaveBeenCalled();

    await act(async () => {
      await getChatState().actions.ensureSessionOnServer(id);
    });
    expect(screen.getByRole('button', { name: /Tools/ })).toBeTruthy();
  });

  it('the picker itself shows no error and no Retry, and nothing is requested', async () => {
    const id = getChatState().actions.openLaunchConversation();
    const { container } = wrap(<ToolsPicker sessionId={id} />);
    await act(async () => {
      await new Promise((r) => setTimeout(r, 30));
    });
    expect(container.textContent).toBe('');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.queryByRole('button', { name: /Retry/ })).toBeNull();
    expect(getMock).not.toHaveBeenCalled();
  });
});
