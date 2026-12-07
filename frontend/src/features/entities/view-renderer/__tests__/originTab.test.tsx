/** The Origin tab: layouts, source artifacts, authorship, permission-gated links. */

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
vi.mock('../EntityProvenance', () => ({
  EntityProvenance: () => <div data-testid="prompt-pills" />,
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

  it('prompt pills for callers who may read prompts', async () => {
    mount(withPrompt);
    expect(await screen.findByTestId('prompt-pills')).toBeInTheDocument();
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
