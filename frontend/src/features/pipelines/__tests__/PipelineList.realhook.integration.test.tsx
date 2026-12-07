/**
 * PipelineList — real-hook integration.
 *
 * `PipelineList.test.tsx` mocks `useTemplateUpdateAvailability`, so it proves the
 * cell renders when the map is already populated. It cannot catch a break between
 * the server envelope and the row lookup. This suite wires the REAL hooks and the
 * REAL server envelope (captured from the deployed dev environment) and asserts
 * the Template version column actually shows the version — the defect found in
 * post-deployment validation.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

import { PipelineList } from '../components/PipelineList';
import type { Pipeline, PipelineConfiguration } from '../types';

const postMock = vi.hoisted(() => vi.fn());
vi.mock('@/shared/api', async (orig) => {
  const actual = (await orig()) as Record<string, unknown>;
  return { ...actual, api: { post: postMock, get: vi.fn() } };
});

const mockUsePipelinesInfinite = vi.fn();
vi.mock('../api', () => ({
  usePipelinesInfinite: (...a: unknown[]) => mockUsePipelinesInfinite(...a),
  useDeletePipeline: () => ({ mutate: vi.fn(), isPending: false }),
  useEnablePipeline: () => ({ mutate: vi.fn(), isPending: false }),
  useDisablePipeline: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock('@/features/review/hooks/useUserLabels', () => ({
  useUserLabels: () => ({
    resolveUser: (id: string | null | undefined) => id ?? '—',
    resolveTeam: (id: string | null | undefined) => id ?? '—',
    userOptions: [],
    teamOptions: [],
    isReady: true,
  }),
}));

const i18n = {
  t: (key: string) => key,
  i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  currentLanguage: 'en',
  changeLanguage: vi.fn(),
  isRTL: false,
  ready: true,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18n }));
vi.mock('@/hooks/useI18n', () => ({ useI18n: () => i18n }));

// `PipelineList` reads `?usesPreset` (the preset library's "used by" deep link), and
// `useSearch` touches router state on first render rather than lazily like
// `useNavigate` — so a suite that renders the list without a router needs both
// stubbed. This suite is about the update-availability hooks, not routing.
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  useSearch: () => ({}),
}));

vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, index) => ({
        index,
        start: index * 45,
        size: 45,
        key: index,
      })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

const emptyConfig: PipelineConfiguration = { nodes: [], edges: [] };
const PIPELINE_ID = 'b8cae21c-7ca0-439c-b072-32740aab6807';

function createPipeline(over: Partial<Pipeline> = {}): Pipeline {
  return {
    pipelineId: PIPELINE_ID,
    tenantId: 'tenant-1',
    name: 'Amazon-Transcribe-Pipeline',
    description: 'Imported from aws-transcribe-pipeline@1.0.0',
    status: 'deployed',
    active: true,
    configuration: emptyConfig,
    currentVersion: 1,
    sourceTemplateId: 'aws-transcribe-pipeline',
    createdAt: '2026-08-17T10:00:00Z',
    updatedAt: '2026-08-17T10:00:00Z',
    ...over,
  } as Pipeline;
}

function pipelinesQuery(pipelines: Pipeline[]) {
  return {
    data: {
      pages: [
        {
          data: {
            items: pipelines,
            pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
          },
        },
      ],
      pageParams: [undefined],
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    dataUpdatedAt: 1,
  };
}

// Verbatim from deployed dev: POST /v1/templates/update-availability
const REAL_TEMPLATES_ENVELOPE = {
  data: {
    items: [
      {
        destination: 'pipelines',
        runtimeResourceId: PIPELINE_ID,
        entry: { plane: 'internal_template', entryId: 'aws-transcribe-pipeline' },
        importedVersion: '1.0.0',
        status: 'current',
      },
    ],
  },
  meta: { timestamp: '2026-08-28T20:00:00Z', requestId: 'r', correlationId: 'c' },
};

function renderList() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return render(
    <QueryClientProvider client={client}>
      <PipelineList />
    </QueryClientProvider>
  );
}

describe('PipelineList with the real update-availability hooks', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    postMock.mockImplementation((url: string) =>
      /templates\/update-availability/.test(url)
        ? Promise.resolve(REAL_TEMPLATES_ENVELOPE)
        : Promise.resolve({ data: { items: [] } })
    );
    mockUsePipelinesInfinite.mockReturnValue(pipelinesQuery([createPipeline()]));
  });

  it('renders the imported template version the server returned', async () => {
    renderList();
    await screen.findByRole('grid');
    // The defect: this stayed as the labelled em-dash even though the response
    // carried importedVersion 1.0.0.
    await waitFor(() => expect(screen.getByText('1.0.0')).toBeInTheDocument(), { timeout: 4000 });
  });

  it('calls the templates update-availability endpoint with the row refs', async () => {
    renderList();
    await screen.findByRole('grid');
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const call = postMock.mock.calls.find((c) =>
      /templates\/update-availability/.test(c[0] as string)
    );
    expect(call?.[1]).toEqual({
      refs: [{ destination: 'pipelines', runtimeResourceId: PIPELINE_ID }],
    });
  });

  it('asks the nodes endpoint using the indexed nodeVersions projection', async () => {
    // The regression: the list payload carries `nodeVersions` and NOT
    // `configuration`, so refs must come from the projection. Before the fix this
    // request was never issued and the count chip could never appear.
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({
          configuration: undefined as unknown as PipelineConfiguration,
          nodeVersions: ['transcribe@1.0.0', 'summarize@2.0.0'],
        }),
      ])
    );
    renderList();
    await screen.findByRole('grid');
    await waitFor(() => {
      const call = postMock.mock.calls.find((c) =>
        /nodes\/update-availability/.test(c[0] as string)
      );
      expect(call).toBeDefined();
      expect(call?.[1]).toEqual({
        nodes: [
          { nodeId: 'transcribe', version: '1.0.0' },
          { nodeId: 'summarize', version: '2.0.0' },
        ],
      });
    });
  });

  it('renders the node-updates count chip when a pinned node is behind', async () => {
    mockUsePipelinesInfinite.mockReturnValue(
      pipelinesQuery([
        createPipeline({
          configuration: undefined as unknown as PipelineConfiguration,
          nodeVersions: ['transcribe@1.0.0'],
          // Hand-built: the Q4 gate permits node updates.
          sourceTemplateId: null,
        }),
      ])
    );
    postMock.mockImplementation((url: string) => {
      if (/templates\/update-availability/.test(url)) {
        return Promise.resolve({
          data: {
            items: [
              { destination: 'pipelines', runtimeResourceId: PIPELINE_ID, status: 'no_lineage' },
            ],
          },
        });
      }
      return Promise.resolve({
        data: {
          items: [
            {
              ref: 'transcribe@1.0.0',
              nodeId: 'transcribe',
              state: 'update_available',
              currentVersion: '1.0.0',
              latestVersion: '1.4.0',
              remedy: { kind: 'node_version_bump', suggestedVersion: '1.4.0' },
            },
          ],
        },
      });
    });

    const { container } = renderList();
    await screen.findByRole('grid');
    await waitFor(() =>
      expect(container.querySelectorAll('[data-node-updates-chip]')).toHaveLength(1)
    );
  });
});
