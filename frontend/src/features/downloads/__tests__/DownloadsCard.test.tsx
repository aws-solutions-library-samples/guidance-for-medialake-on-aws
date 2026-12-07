import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const get = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { get: (...args: unknown[]) => get(...args), post: vi.fn(), delete: vi.fn() },
}));

import { DownloadsCard } from '../components/DownloadsCard';

function wrapper(scopes: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const ability = createAbilityFor(createUser({ scopes }));
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

describe('DownloadsCard permissions', () => {
  beforeEach(() => {
    get.mockReset();
    get.mockResolvedValue({ data: { items: [], nextCursor: null } });
  });

  it('lists downloads for a user who can download', async () => {
    render(<DownloadsCard />, { wrapper: wrapper(['assets:download']) });
    expect(await screen.findByTestId('profile-downloads-card')).toBeInTheDocument();
    expect(get).toHaveBeenCalledWith('downloads', expect.anything());
  });

  it('is the long history: pages with the server cursor on "Show more"', async () => {
    const row = (id: string) => ({
      jobId: id,
      name: id,
      kind: 'zip',
      state: 'ready',
      isActive: false,
      fileCount: 1,
      totalBytes: 1,
      createdAt: '2026-11-01T00:00:00Z',
    });
    get.mockReset();
    get
      .mockResolvedValueOnce({ data: { items: [row('p1')], nextCursor: 'c2' } })
      .mockResolvedValueOnce({ data: { items: [row('p2')], nextCursor: null } });
    render(<DownloadsCard />, { wrapper: wrapper(['assets:download']) });
    await screen.findByTestId('download-job-p1');
    fireEvent.click(screen.getByTestId('profile-downloads-more'));
    await screen.findByTestId('download-job-p2');
    expect(get.mock.calls[1][1]).toMatchObject({ searchParams: { limit: 25, cursor: 'c2' } });
    expect(screen.queryByTestId('profile-downloads-more')).toBeNull();
  });

  it('renders nothing and fetches nothing without assets:download', () => {
    // Found in Chromium on a test deployment: a Viewer's /me showed "Your downloads could not be
    // loaded" because the list endpoint (correctly) answers 403.
    render(<DownloadsCard focusJobId="j1" />, { wrapper: wrapper(['assets:read']) });
    expect(screen.queryByTestId('profile-downloads-card')).toBeNull();
    expect(get).not.toHaveBeenCalled();
  });
});
