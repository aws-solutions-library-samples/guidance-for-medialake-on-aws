/**
 * The widget catalog read needs `dashboards:read`. A user without it (an Agents-only user) must
 * not send the request: the server answers 403 and the client would log it as an error.
 */
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

let allowed = false;
const apiGet = vi.hoisted(() => vi.fn());

vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) =>
      allowed && action === 'read' && subject === 'Dashboard',
  }),
}));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: apiGet } };
});

import { useWidgetDefinitions } from '../hooks';

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

describe('useWidgetDefinitions permission', () => {
  beforeEach(() => apiGet.mockReset());

  it('sends no request for a user who cannot read dashboards', async () => {
    allowed = false;
    const { result } = renderHook(() => useWidgetDefinitions(), { wrapper: wrapper() });
    await new Promise((r) => setTimeout(r, 20));
    expect(apiGet).not.toHaveBeenCalled();
    expect(result.current.isError).toBe(false);
  });

  it('reads the catalog for a user who can', async () => {
    allowed = true;
    apiGet.mockResolvedValue({ data: { items: [{ type: 'x' }] } });
    const { result } = renderHook(() => useWidgetDefinitions(), { wrapper: wrapper() });
    await waitFor(() => expect(result.current.data).toEqual([{ type: 'x' }]));
    expect(apiGet).toHaveBeenCalledWith('dashboards/widgets/definitions');
  });
});
