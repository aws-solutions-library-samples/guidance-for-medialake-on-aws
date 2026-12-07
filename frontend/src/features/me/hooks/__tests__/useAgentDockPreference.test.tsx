/**
 * The assistant box preference. The point to pin: hiding the box and recording that its
 * notice was shown go out as ONE settings save, because the PATCH is a read-modify-write of
 * the user's whole settings item and two in flight together can lose one.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ReactNode } from 'react';
import { act, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { meKeys } from '@/shared/api/queryKeys';

vi.mock('@/features/auth/store/authStore', () => ({
  useAuthUser: () => ({ id: 'u-1', tenantId: 't-1' }),
}));

let settings: Record<string, unknown> | undefined;
const mutate = vi.fn();
vi.mock('../../api/meHooks', () => ({
  useSettings: () => ({ data: settings }),
  useUpdateSettings: () => ({ mutate }),
}));

import { AGENT_DOCK_HIDDEN_NOTICE, useAgentDockPreference } from '../useAgentDockPreference';

let client: QueryClient;
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={client}>{children}</QueryClientProvider>
);

beforeEach(() => {
  client = new QueryClient();
  settings = {
    appearance: { mode: 'dark' },
    onboarding: { offered: { 'tour-search': true } },
  };
  client.setQueryData(meKeys.detail('settings'), settings);
  mutate.mockReset();
});

describe('useAgentDockPreference', () => {
  it('is shown, and the notice unseen, when nothing is saved', () => {
    const { result } = renderHook(() => useAgentDockPreference(), { wrapper });
    expect(result.current.shown).toBe(true);
    expect(result.current.noticeSeen).toBe(false);
  });

  it('hides and marks the notice seen in a single save', () => {
    const { result } = renderHook(() => useAgentDockPreference(), { wrapper });
    act(() => result.current.setEnabled(false, { markNoticeSeen: true }));
    expect(mutate).toHaveBeenCalledTimes(1);
    expect(mutate.mock.calls[0][0]).toEqual({
      appearance: { showAgentDock: false },
      onboarding: { offered: { [AGENT_DOCK_HIDDEN_NOTICE]: true } },
    });
    // Applied to the cache at once, keeping what was already there.
    expect(client.getQueryData(meKeys.detail('settings'))).toEqual({
      appearance: { mode: 'dark', showAgentDock: false },
      onboarding: { offered: { 'tour-search': true, [AGENT_DOCK_HIDDEN_NOTICE]: true } },
    });
  });

  it('a plain show or hide leaves onboarding alone', () => {
    const { result } = renderHook(() => useAgentDockPreference(), { wrapper });
    act(() => result.current.setEnabled(true));
    expect(mutate.mock.calls[0][0]).toEqual({ appearance: { showAgentDock: true } });
  });

  it('reports a notice already shown', () => {
    settings = {
      appearance: { showAgentDock: false },
      onboarding: { offered: { [AGENT_DOCK_HIDDEN_NOTICE]: true } },
    };
    const { result } = renderHook(() => useAgentDockPreference(), { wrapper });
    expect(result.current.shown).toBe(false);
    expect(result.current.noticeSeen).toBe(true);
  });
});
