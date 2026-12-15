/** The Provenance tab: layouts, prompts and models, source artifacts, authorship, gated links. */

import { render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
let denied = new Set<string>();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { ...actual.api, get: (url: string, options?: unknown) => mockGet(url, options) },
  };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));
vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (_action: string, subject: string) => subject !== 'User' && !denied.has(subject),
  }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));
vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: () => ({
    data: {
      data: {
        items: [{ userId: 'u-maria', givenName: 'Maria', familyName: 'Ruiz', email: 'm@x' }],
      },
    },
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({
    children,
    to,
    ...rest
  }: { children: React.ReactNode; to: string } & Record<string, unknown>) => (
    <a href={to} data-testid={rest['data-testid'] as string}>
      {children}
    </a>
  ),
}));
// The prompt list opens the prompt panel, which pulls in the prompts feature. What
// this file pins is that the tab hands it the stamp in the readable `list` layout.
vi.mock('@/features/asset-detail/components/metadata/GenerationSource', () => ({
  GenerationSource: (props: {
    layout?: string;
    provenance?: { contributions?: unknown[] } | null;
    subtitle?: string;
    'data-testid'?: string;
  }) => (
    <div
      data-testid="prompt-pills"
      data-layout={props.layout}
      data-subtitle={props.subtitle ?? ''}
      data-contributions={props.provenance?.contributions?.length ?? 0}
    />
  ),
}));

import { OriginTab } from '../activity/OriginTab';

const stamp = (overrides: Record<string, unknown> = {}) => ({
  origin: 'pipeline',
  actor: { kind: 'service', id: 'svc' },
  contributions: [],
  derivedFrom: [],
  writtenAt: '2026-11-17T10:00:00Z',
  ...overrides,
});

function mount(entity: Record<string, unknown>) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <OriginTab
        entity={
          { id: 'e1', createdBy: 'u-maria', createdAt: '2026-11-01T00:00:00Z', ...entity } as never
        }
        entityId="e1"
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockResolvedValue({ data: { items: [], nextCursor: null } });
  denied = new Set();
});

describe('layouts', () => {
  it('person: names the creator and when', async () => {
    mount({ provenance: stamp({ origin: 'user', actor: { kind: 'user', id: 'u-maria' } }) });
    expect(await screen.findByTestId('origin-layout-person')).toBeInTheDocument();
    expect(screen.getByTestId('origin-person-name')).toHaveTextContent('Maria Ruiz');
  });

  it('pipeline: pipeline, version, step, node version, and run id', async () => {
    mount({
      provenance: stamp({
        writerRun: {
          executionId: 'exec-1',
          nodeRunId: 'n1',
          pipeline: { kind: 'pipeline', id: 'p1', nameAtWrite: 'News interview', version: 7 },
          node: { kind: 'node', id: 'm', nameAtWrite: 'materialize_graph', version: '1.3.2' },
        },
      }),
    });
    const layout = await screen.findByTestId('origin-layout-pipeline');
    expect(layout.textContent).toContain('News interview v7');
    expect(layout.textContent).toContain('materialize_graph');
    expect(layout.textContent).toContain('v1.3.2');
    expect(screen.getByTestId('origin-run')).toHaveTextContent('exec-1');
  });

  it('agent: agent, session id and the principal', async () => {
    mount({
      provenance: stamp({
        origin: 'agent',
        agentRun: {
          invocationId: 'i1',
          agent: { kind: 'agent', id: 'a1', nameAtWrite: 'Curator' },
          sessionId: 'sess-42',
          principal: { kind: 'user', id: 'u-maria' },
        },
      }),
    });
    expect(await screen.findByTestId('origin-layout-agent')).toHaveTextContent('Curator');
    expect(screen.getByTestId('origin-session')).toHaveTextContent('sess-42');
  });

  it('shows the empty state and reads no activity when nothing was recorded', async () => {
    mount({ provenance: null });
    expect(await screen.findByTestId('origin-empty')).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalled();
  });
});

describe('permission-gated links', () => {
  const withRun = {
    provenance: stamp({
      writerRun: {
        executionId: 'exec-1',
        nodeRunId: 'n1',
        pipeline: { kind: 'pipeline', id: 'p1', nameAtWrite: 'News' },
        node: { kind: 'node', id: 'm', nameAtWrite: 'step' },
      },
    }),
  };

  it('links the run when the caller may open executions', async () => {
    mount(withRun);
    expect(await screen.findByTestId('origin-run-link')).toBeInTheDocument();
  });

  it('shows the run id as text when the caller may not', async () => {
    denied = new Set(['PipelineExecution']);
    mount(withRun);
    await screen.findByTestId('origin-run');
    expect(screen.queryByTestId('origin-run-link')).not.toBeInTheDocument();
    expect(screen.getByTestId('origin-run')).toHaveTextContent('exec-1');
  });

  const withPrompt = {
    provenance: stamp({
      contributions: [
        {
          role: 'r',
          invocationId: 'i',
          assurance: 'attested',
          model: { kind: 'model', id: 'm', nameAtWrite: 'Nova Pro', coordinate: 'amazon/nova-pro' },
          prompt: { kind: 'prompt', id: 'pr1', nameAtWrite: 'Interview summary', version: 3 },
        },
      ],
    }),
  };

  it('prompt pills for callers who may read prompts, in the readable list layout', async () => {
    mount(withPrompt);
    const pills = await screen.findByTestId('prompt-pills');
    expect(pills).toHaveAttribute('data-layout', 'list');
    expect(pills).toHaveAttribute('data-contributions', '1');
    // The model is text beside the pills: the pills alone never named it, and the
    // page no longer does.
    expect(screen.getByTestId('origin-generation-models')).toHaveTextContent('Nova Pro');
  });

  it('prompt and model as plain name + version otherwise', async () => {
    denied = new Set(['Prompt']);
    mount(withPrompt);
    const text = await screen.findByTestId('origin-generation-text');
    expect(text.textContent).toContain('Interview summary v3');
    expect(text.textContent).toContain('Nova Pro');
    expect(screen.queryByTestId('prompt-pills')).not.toBeInTheDocument();
  });
});

describe('source artifacts and metadata authorship', () => {
  it('lists source artifacts, or says there are none', async () => {
    mount({
      provenance: stamp({
        derivedFrom: [
          { kind: 'asset', id: 'a-1' },
          { kind: 'metadata', id: 'a-1', version: 4, namespace: 'transcript' },
        ],
      }),
    });
    const sources = await screen.findByTestId('origin-sources');
    expect(within(sources).getAllByRole('listitem')).toHaveLength(2);
    expect(sources.textContent).toContain('asset a-1');
    expect(sources.textContent).toContain('v4 · transcript');
  });

  it('says no source artifacts were recorded', async () => {
    mount({ provenance: stamp() });
    expect(await screen.findByTestId('origin-sources')).toHaveTextContent(
      'ACTIVITY.ORIGIN_SOURCES_NONE'
    );
  });

  it('shows the latest writer per namespace, newest write wins', async () => {
    mockGet.mockResolvedValue({
      data: {
        nextCursor: null,
        items: [
          {
            activityId: 'a1',
            operationId: 'o',
            entityId: 'e1',
            kind: 'metadata.written',
            role: 'primary',
            occurredAt: '2026-11-17T10:00:00Z',
            actor: { type: 'service', id: 's' },
            namespace: 'entity.interview',
            toVersion: 4,
            provenance: { writerRun: { pipeline: { nameAtWrite: 'News' } } },
          },
          {
            activityId: 'a2',
            operationId: 'o',
            entityId: 'e1',
            kind: 'metadata.written',
            role: 'primary',
            occurredAt: '2026-11-16T10:00:00Z',
            actor: { type: 'user', id: 'u-maria' },
            namespace: 'entity.interview',
            toVersion: 3,
          },
          {
            activityId: 'a3',
            operationId: 'o',
            entityId: 'e1',
            kind: 'metadata.written',
            role: 'primary',
            occurredAt: '2026-11-15T10:00:00Z',
            actor: { type: 'user', id: 'u-maria' },
            namespace: 'bio',
            toVersion: 1,
          },
        ],
      },
    });
    mount({ provenance: stamp() });
    await waitFor(() => expect(screen.getAllByTestId('origin-metadata-row')).toHaveLength(2));
    const [bio, interview] = screen.getAllByTestId('origin-metadata-row');
    // A namespace with no catalog name is humanized, never shown raw.
    expect(bio.textContent).toContain('Bio');
    expect(interview.textContent).toContain('Interview');
    expect(interview.textContent).not.toContain('entity.interview');
    expect(bio.textContent).toContain('Maria Ruiz');
    expect(interview.textContent).toContain('v4');
    expect(interview.textContent).toContain('ACTIVITY.ACTOR_PIPELINE');
    const activityCall = mockGet.mock.calls.find(([url]) => String(url).includes('/activity'));
    expect(activityCall?.[1]).toMatchObject({
      searchParams: { kind: 'metadata.promoted,metadata.rolled_back,metadata.written' },
    });
  });

  it('does not read activity for a caller who may not', async () => {
    denied = new Set(['EntityActivity']);
    mount({ provenance: stamp() });
    await screen.findByTestId('origin-sources');
    expect(screen.queryByTestId('origin-metadata')).not.toBeInTheDocument();
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('/activity'))).toBe(false);
  });
});

/**
 * The page no longer states who wrote a metadata version: the card's writer · model ·
 * date line and its prompt line moved here. So this block has to carry what they
 * carried, for every reader who could see the card.
 */
describe('metadata: what the card footer used to say', () => {
  const version = (overrides: Record<string, unknown> = {}) => ({
    version: 3,
    createdBy: 'run-1',
    createdByRunId: 'run-1',
    executionId: 'exec-9',
    createdAt: '2026-11-17T10:00:00Z',
    confidence: 0.82,
    provenance: stamp({
      writerRun: {
        executionId: 'exec-9',
        nodeRunId: 'run-1',
        pipeline: { kind: 'pipeline', id: 'p1', nameAtWrite: 'Live interviews' },
        node: { kind: 'node', id: 'm', nameAtWrite: 'materialize' },
      },
      contributions: [
        {
          role: 'generation',
          invocationId: 'i-1',
          assurance: 'asserted',
          model: { kind: 'model', id: 'm', nameAtWrite: 'Claude Sonnet', coordinate: 'b/claude' },
          prompt: { kind: 'prompt', id: 'pr9', nameAtWrite: 'Interview summary', version: 2 },
        },
      ],
    }),
    ...overrides,
  });

  /** Activity is empty; the versions read answers per namespace. */
  function serveVersions(byNamespace: Record<string, unknown[]>) {
    mockGet.mockImplementation((url: string) => {
      const match = /metadata\/([^/]+)\/versions/.exec(String(url));
      if (match) {
        const namespace = decodeURIComponent(match[1]);
        const versions = byNamespace[namespace] ?? [];
        return Promise.resolve({
          data: {
            entityId: 'e1',
            namespace,
            aliases: { production: versions.length ? 3 : null, candidate: null },
            versions,
          },
        });
      }
      return Promise.resolve({ data: { items: [], nextCursor: null } });
    });
  }

  it('names the writer as a run link, the model, the prompt and the confidence', async () => {
    serveVersions({ 'entity.person': [version()] });
    mount({ provenance: stamp(), metadata: { 'entity.person': { description: 'x' } } });

    const row = await screen.findByTestId('origin-metadata-row');
    expect(row.textContent).toContain('Person');
    expect(row.textContent).toContain('v3');
    await waitFor(() => expect(within(row).getByTestId('origin-metadata-run-link')).toBeVisible());
    expect(within(row).getByTestId('origin-metadata-run-link').textContent).toContain(
      'Live interviews'
    );
    expect(within(row).getByTestId('origin-metadata-confidence')).toHaveTextContent('82');
    expect(within(row).getByTestId('origin-metadata-generation-models')).toHaveTextContent(
      'Claude Sonnet'
    );
    const pills = within(row).getByTestId('prompt-pills');
    expect(pills).toHaveAttribute('data-layout', 'list');
    // The prompt panel's subtitle is the namespace as a person knows it.
    expect(pills).toHaveAttribute('data-subtitle', 'Person');
  });

  it('shows the writer as text for a caller who may not open runs', async () => {
    denied = new Set(['PipelineExecution']);
    serveVersions({ 'entity.person': [version()] });
    mount({ provenance: stamp(), metadata: { 'entity.person': { description: 'x' } } });

    const row = await screen.findByTestId('origin-metadata-row');
    await waitFor(() => expect(row.textContent).toContain('Live interviews'));
    expect(within(row).queryByTestId('origin-metadata-run-link')).not.toBeInTheDocument();
  });

  it('lists the metadata the entity holds for a caller who may not read activity', async () => {
    denied = new Set(['EntityActivity']);
    serveVersions({ 'entity.person': [version()] });
    mount({ provenance: stamp(), metadata: { 'entity.person': { description: 'x' } } });

    const row = await screen.findByTestId('origin-metadata-row');
    await waitFor(() => expect(row.textContent).toContain('Live interviews'));
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('/activity'))).toBe(false);
  });

  it('lists it for an entity with no creation stamp, still without reading activity', async () => {
    serveVersions({ 'entity.person': [version()] });
    mount({ provenance: null, metadata: { 'entity.person': { description: 'x' } } });

    expect(await screen.findByTestId('origin-empty')).toBeInTheDocument();
    const row = await screen.findByTestId('origin-metadata-row');
    await waitFor(() => expect(row.textContent).toContain('Live interviews'));
    expect(mockGet.mock.calls.some(([url]) => String(url).includes('/activity'))).toBe(false);
  });

  it('draws no row for a held key whose version read has nothing to say', async () => {
    serveVersions({});
    mount({ provenance: stamp(), metadata: { sortName: 'Izad, Reza' } });

    await screen.findByTestId('origin-metadata');
    await waitFor(() =>
      expect(mockGet.mock.calls.some(([url]) => String(url).includes('/versions'))).toBe(true)
    );
    expect(screen.queryByTestId('origin-metadata-row')).not.toBeInTheDocument();
  });

  it('shows the namespace id only when two namespaces share a label', async () => {
    serveVersions({
      'entity.person': [version()],
      'editorial.person': [version({ version: 1 })],
      bio: [version({ version: 1 })],
    });
    mount({
      provenance: stamp(),
      metadata: { 'entity.person': { a: 1 }, 'editorial.person': { b: 2 }, bio: { c: 3 } },
    });

    await waitFor(() => expect(screen.getAllByTestId('origin-metadata-row')).toHaveLength(3));
    const rows = screen.getAllByTestId('origin-metadata-row');
    const text = (namespace: string) => rows.find((row) => row.textContent?.includes(namespace));
    expect(text('entity.person')).toBeDefined();
    expect(text('editorial.person')).toBeDefined();
    // `bio` has a label of its own, so its id stays out of sight.
    expect(rows.some((row) => /Bio/.test(row.textContent ?? ''))).toBe(true);
    expect(rows.filter((row) => row.textContent?.includes('bio'))).toHaveLength(0);
  });
});

describe('external ids', () => {
  it('lists the ids the entity is known by in other systems', async () => {
    mount({ provenance: stamp(), externalIds: { wikidata: 'Q42', imdb: 'nm0010930', blank: '' } });
    const block = await screen.findByTestId('origin-external-ids');
    expect(block).toHaveTextContent('DETAIL.EXTERNAL_IDS');
    expect(block).toHaveTextContent('wikidata');
    expect(block).toHaveTextContent('Q42');
    expect(block).toHaveTextContent('nm0010930');
    // An id with no value says nothing, so it gets no row.
    expect(block).not.toHaveTextContent('blank');
  });

  it('shows them for an entity with no creation stamp too', async () => {
    mount({ provenance: null, externalIds: { wikidata: 'Q42' } });
    expect(await screen.findByTestId('origin-external-ids')).toHaveTextContent('Q42');
  });

  it('draws no block when there are none', async () => {
    mount({ provenance: stamp() });
    await screen.findByTestId('origin-sources');
    expect(screen.queryByTestId('origin-external-ids')).not.toBeInTheDocument();
  });
});

describe('reading rules', () => {
  it('gives every block a heading and puts the date beside the relative time', async () => {
    mount({
      provenance: stamp({
        writerRun: {
          executionId: 'exec-1',
          nodeRunId: 'n1',
          pipeline: { kind: 'pipeline', id: 'p1', nameAtWrite: 'News' },
          node: { kind: 'node', id: 'm', nameAtWrite: 'step' },
        },
      }),
    });
    const creation = await screen.findByTestId('origin-creation');
    expect(within(creation).getByRole('heading', { level: 3 })).toHaveTextContent(
      'ACTIVITY.ORIGIN_HEADING'
    );
    expect(within(creation).getByTestId('origin-when-absolute').textContent).toMatch(/2026/);
    for (const id of ['origin-sources', 'origin-metadata']) {
      expect(
        within(await screen.findByTestId(id)).getByRole('heading', { level: 3 })
      ).toBeInTheDocument();
    }
  });
});
