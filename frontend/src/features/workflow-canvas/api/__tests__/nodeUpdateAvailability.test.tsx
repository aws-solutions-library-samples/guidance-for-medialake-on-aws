/**
 * useNodeUpdateAvailability — the bulk node read.
 *
 * Mirrors the templates hook's guards: one call per graph, refs at the top
 * level, no call on an empty set, and the map keyed the way a node looks itself
 * up (`{nodeId}@{version}`).
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  nodeUpdateKeyOf,
  useNodeUpdateAvailability,
  type NodeUpdateRef,
} from '../nodeUpdateAvailability';

const postMock = vi.hoisted(() => vi.fn());

vi.mock('@/shared/api', () => ({ api: { post: postMock, get: vi.fn() } }));

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
}

const REFS: NodeUpdateRef[] = [
  { nodeId: 'transcribe', version: '1.0.0' },
  { nodeId: 'summarize', version: '2.1.0' },
];

describe('useNodeUpdateAvailability', () => {
  beforeEach(() => {
    postMock.mockReset();
    postMock.mockResolvedValue({ data: { items: [] } });
  });

  it('posts the node set at the top level of the body', async () => {
    const { result } = renderHook(() => useNodeUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    expect(postMock).toHaveBeenCalledTimes(1);
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('nodes/update-availability');
    expect(body).toEqual({
      nodes: [
        { nodeId: 'transcribe', version: '1.0.0' },
        { nodeId: 'summarize', version: '2.1.0' },
      ],
    });
  });

  it('does not call the route with an empty graph', async () => {
    const { result } = renderHook(() => useNodeUpdateAvailability([]), { wrapper });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(postMock).not.toHaveBeenCalled();
  });

  it('keys the returned map by {nodeId}@{version}', async () => {
    postMock.mockResolvedValue({
      data: {
        items: [
          {
            ref: 'transcribe@1.0.0',
            nodeId: 'transcribe',
            state: 'update_available',
            latestVersion: '1.4.0',
          },
        ],
      },
    });
    const { result } = renderHook(() => useNodeUpdateAvailability(REFS), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));

    const key = nodeUpdateKeyOf(REFS[0]);
    expect(key).toBe('transcribe@1.0.0');
    expect(result.current.data?.[key]?.state).toBe('update_available');
  });
});
