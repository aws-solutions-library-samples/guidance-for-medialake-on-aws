/**
 * Reproduction: the pipelines list must render the template version that the real
 * `POST /templates/update-availability` response carries.
 *
 * Unlike `PipelineList.test.tsx`, this suite does NOT mock
 * `useTemplateUpdateAvailability` — it exercises the real hook against the real
 * server envelope so a mismatch between the response shape and the row lookup is
 * caught here instead of only in a deployed environment.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  updateAvailabilityKeyOf,
  useTemplateUpdateAvailability,
} from '@/features/templates/api/updateAvailability';

const postMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', () => ({ api: { post: postMock, get: vi.fn() } }));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

// Captured verbatim from the deployed dev environment (account 123456789012),
// POST /v1/templates/update-availability, admin role.
const REAL_ENVELOPE = {
  data: {
    items: [
      {
        destination: 'pipelines',
        runtimeResourceId: '1cd2c3f9-dc0e-4d76-b766-f03a7b42ba20',
        entry: { plane: 'internal_template', entryId: 'default-image-pipeline' },
        importedVersion: '1.4.1',
        status: 'current',
      },
    ],
  },
  meta: { timestamp: '2026-08-28T20:00:00Z', requestId: 'r', correlationId: 'c' },
};

describe('useTemplateUpdateAvailability against the real server envelope', () => {
  beforeEach(() => {
    postMock.mockReset();
    postMock.mockResolvedValue(REAL_ENVELOPE);
  });

  it('keys the map so a row can look itself up by destination + pipelineId', async () => {
    const refs = [
      { destination: 'pipelines', runtimeResourceId: '1cd2c3f9-dc0e-4d76-b766-f03a7b42ba20' },
    ];
    const { result } = renderHook(() => useTemplateUpdateAvailability(refs), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const key = updateAvailabilityKeyOf(refs[0]);
    expect(Object.keys(result.current.data ?? {})).toEqual([key]);
    expect(result.current.data?.[key]?.importedVersion).toBe('1.4.1');
    expect(result.current.data?.[key]?.status).toBe('current');
  });
});
