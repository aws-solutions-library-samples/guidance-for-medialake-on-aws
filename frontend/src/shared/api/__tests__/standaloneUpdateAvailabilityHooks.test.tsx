/**
 * Standalone-version update-availability hooks (prompts / agents).
 *
 * One shared pattern per domain: post refs at the top level, key the map the way
 * a resource looks itself up. Contract is tested per domain; the compute is the
 * backend's.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  promptUpdateKeyOf,
  usePromptUpdateAvailability,
} from '@/features/prompts/api/updateAvailability';
import {
  skillUpdateKeyOf,
  useSkillUpdateAvailability,
} from '@/features/agents/api/updateAvailability';

const postMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({ api: { post: postMock, get: vi.fn() } }));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

describe('standalone update-availability hooks', () => {
  beforeEach(() => {
    postMock.mockReset();
    postMock.mockResolvedValue({ data: { items: [] } });
  });

  it('prompts: posts to prompts/update-availability with integer versions', async () => {
    const { result } = renderHook(
      () => usePromptUpdateAvailability([{ promptId: 'p1', version: 1 }]),
      { wrapper }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(postMock.mock.calls[0][0]).toBe('prompts/update-availability');
    expect(postMock.mock.calls[0][1]).toEqual({ refs: [{ promptId: 'p1', version: 1 }] });
    expect(promptUpdateKeyOf({ promptId: 'p1', version: 1 })).toBe('p1@1');
  });

  it('agents: posts to agents/skills/update-availability with selector', async () => {
    const { result } = renderHook(
      () => useSkillUpdateAvailability([{ skillId: 'sk1', selector: 'pinned', version: '1.0.0' }]),
      { wrapper }
    );
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(postMock.mock.calls[0][0]).toBe('agents/skills/update-availability');
    expect(postMock.mock.calls[0][1]).toEqual({
      refs: [{ skillId: 'sk1', selector: 'pinned', version: '1.0.0' }],
    });
    expect(skillUpdateKeyOf({ skillId: 'sk1', selector: 'pinned', version: '1.0.0' })).toBe(
      'sk1@1.0.0'
    );
  });

  it('none of them call the route with an empty page', async () => {
    renderHook(() => usePromptUpdateAvailability([]), { wrapper });
    renderHook(() => useSkillUpdateAvailability([]), { wrapper });
    expect(postMock).not.toHaveBeenCalled();
  });
});
