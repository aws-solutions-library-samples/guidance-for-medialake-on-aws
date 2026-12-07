/** Agent list and detail, skill list and detail, and the API client. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const patchMock = vi.fn();
const putMock = vi.fn();
const deleteMock = vi.fn();
const navigateMock = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: {
      get: (...a: unknown[]) => getMock(...a),
      post: (...a: unknown[]) => postMock(...a),
      patch: (...a: unknown[]) => patchMock(...a),
      put: (...a: unknown[]) => putMock(...a),
      delete: (...a: unknown[]) => deleteMock(...a),
    },
  };
});
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigateMock,
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      o && 'version' in o ? `${k}:${String(o.version)}` : k,
  }),
}));
vi.mock('@/utils/logger');
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: () => true }) }));
vi.mock('../components/AgentsUsagePanel', () => ({ AgentsUsagePanel: () => null }));
vi.mock('../components/AgentCostPanel', () => ({ AgentCostPanel: () => null }));

import { AgentListPage } from '../components/AgentListPage';
import { AgentDetailPage } from '../components/AgentDetailPage';
import { SkillRegistryPage } from '../components/SkillRegistryPage';
import { SkillDetailPage } from '../components/SkillDetailPage';
import { createAgent, listSkills, publishAgentVersion } from '../api/agentsApi';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const page = <T,>(items: T[]) => ({
  data: { items, pagination: { nextCursor: null, hasMore: false, pageSize: 100 } },
});

const agent = (over: Record<string, unknown> = {}) => ({
  id: 'ag-1',
  ownerScope: 'tenant',
  displayName: 'Tagger',
  capabilities: [],
  defaultVersion: '1',
  status: 'active',
  systemManaged: false,
  ...over,
});
const version = {
  version: '1',
  instructions: 'Tag assets.',
  skillRefs: [],
  directToolIds: ['t-1'],
  supportedModels: { rule: 'all-active-chat-profiles' },
  defaultModelProfileId: 'sonnet-5-5',
};

function routes(map: Record<string, unknown>) {
  getMock.mockImplementation(async (url: string) => {
    const path = url.split('?')[0];
    if (!(path in map)) throw Object.assign(new Error(`no ${path}`), { status: 404 });
    return map[path];
  });
}

beforeEach(() => {
  for (const m of [getMock, postMock, patchMock, putMock, deleteMock, navigateMock]) m.mockReset();
});

describe('agentsApi', () => {
  it('sends an Idempotency-Key on a create and a publish', async () => {
    postMock.mockResolvedValue({ data: agent() });
    await createAgent({ ownerScope: 'tenant', displayName: 'X' });
    await publishAgentVersion('ag-1', {
      instructions: 'i',
      supportedModels: { rule: 'all-active-chat-profiles' },
      defaultModelProfileId: 'm',
      limits: { maxInvocations: 1, maxDurationSeconds: 1, maxDelegationDepth: 0 },
    });
    expect(postMock.mock.calls[0][0]).toBe('agents');
    expect(postMock.mock.calls[1][0]).toBe('agents/ag-1/versions');
    for (const call of postMock.mock.calls) {
      expect(call[2].headers['Idempotency-Key']).toMatch(/[0-9a-f-]{36}/);
    }
    expect(postMock.mock.calls[0][2].headers['Idempotency-Key']).not.toBe(
      postMock.mock.calls[1][2].headers['Idempotency-Key']
    );
  });

  it('sends the owner filter to the server', async () => {
    getMock.mockResolvedValue(page([]));
    await listSkills({ ownerScope: 'team' });
    expect(getMock.mock.calls[0][0]).toBe('agents/skills?ownerScope=team&pageSize=100');
  });
});

describe('AgentListPage', () => {
  it('lists agents by display name and creates one as a tenant draft', async () => {
    routes({
      agents: page([agent(), agent({ id: 'ag-2', displayName: 'Old', status: 'retired' })]),
    });
    postMock.mockResolvedValue({ data: agent({ id: 'ag-new', status: 'draft' }) });
    wrap(<AgentListPage />);

    expect(await screen.findByText('Tagger')).toBeInTheDocument();
    expect(screen.getAllByText('LIST.VERSION:1')).toHaveLength(2);

    await userEvent.click(screen.getByRole('button', { name: 'LIST.CREATE' }));
    await userEvent.type(screen.getByLabelText('CREATE_MODAL.NAME'), 'New agent');
    await userEvent.click(screen.getByRole('button', { name: 'CREATE_MODAL.CREATE' }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toEqual({
      ownerScope: 'tenant',
      displayName: 'New agent',
      capabilities: [],
    });
    await waitFor(() =>
      expect(navigateMock).toHaveBeenCalledWith({
        to: '/workflows/agents/$agentId',
        params: { agentId: 'ag-new' },
      })
    );
  });
});

describe('AgentDetailPage', () => {
  const base = {
    'agents/ag-1': { data: agent() },
    'agents/ag-1/versions': page([version, { ...version, version: '2' }]),
    'agents/ag-1/versions/1': { data: version },
    'agents/skills': page([]),
    'agents/tools': page([{ id: 't-1', name: 'Get asset' }]),
    'agents/models': page([{ id: 'sonnet-5-5', displayName: 'Sonnet 5.5', providerModelId: 'x' }]),
  };

  it('shows the default version with tool names, and makes another version the default', async () => {
    routes(base);
    putMock.mockResolvedValue({ data: agent({ defaultVersion: '2' }) });
    wrap(<AgentDetailPage agentId="ag-1" />);

    expect(await screen.findByText('Tag assets.')).toBeInTheDocument();
    expect(screen.getByText('Get asset')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'DETAIL.MAKE_DEFAULT' }));
    await waitFor(() =>
      expect(putMock).toHaveBeenCalledWith('agents/ag-1/default-version', { version: '2' })
    );
  });

  it('publishes a version from the default one', async () => {
    routes(base);
    postMock.mockResolvedValue({ data: { ...version, version: '3' } });
    wrap(<AgentDetailPage agentId="ag-1" />);

    await userEvent.click(await screen.findByRole('button', { name: 'DETAIL.PUBLISH' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.PUBLISH' }));

    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('agents/ag-1/versions');
    expect(body).toMatchObject({
      instructions: 'Tag assets.',
      defaultModelProfileId: 'sonnet-5-5',
      supportedModels: { rule: 'all-active-chat-profiles' },
      directToolIds: ['t-1'],
      skillRefs: [],
      // All three limits, carried from the base version or the defaults.
      limits: { maxInvocations: 25, maxDurationSeconds: 900, maxDelegationDepth: 2 },
    });
  });

  it('reads the default version on its own', async () => {
    routes(base);
    wrap(<AgentDetailPage agentId="ag-1" />);
    await screen.findByText('Tag assets.');
    expect(getMock.mock.calls.map((c) => String(c[0]))).toContain('agents/ag-1/versions/1');
  });

  it('renames with a PATCH that carries only the display name', async () => {
    routes(base);
    patchMock.mockResolvedValue({ data: agent({ displayName: 'Tagger 2' }) });
    wrap(<AgentDetailPage agentId="ag-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'DETAIL.RENAME' }));
    const dialog = await screen.findByRole('dialog');
    const field = within(dialog).getByLabelText('DETAIL.NAME');
    await userEvent.clear(field);
    await userEvent.type(field, 'Tagger 2');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.SAVE' }));
    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledWith('agents/ag-1', { displayName: 'Tagger 2' })
    );
  });

  it('starts a first version on the first chat model', async () => {
    routes({
      ...base,
      'agents/ag-1': { data: agent({ defaultVersion: null }) },
      'agents/ag-1/versions': page([]),
    });
    postMock.mockResolvedValue({ data: { ...version } });
    wrap(<AgentDetailPage agentId="ag-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'DETAIL.PUBLISH' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByLabelText('DETAIL.INSTRUCTIONS'), 'Do it.');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.PUBLISH' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toMatchObject({ defaultModelProfileId: 'sonnet-5-5' });
  });

  it('disables an active agent through PATCH status', async () => {
    routes(base);
    patchMock.mockResolvedValue({ data: agent({ status: 'disabled' }) });
    wrap(<AgentDetailPage agentId="ag-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'DETAIL.DISABLE' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.DISABLE' }));
    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledWith('agents/ag-1', { status: 'disabled' })
    );
  });

  it('is read-only for a system-managed agent', async () => {
    routes({ ...base, 'agents/ag-1': { data: agent({ systemManaged: true }) } });
    wrap(<AgentDetailPage agentId="ag-1" />);
    expect(await screen.findByText('DETAIL.TYPE_SYSTEM')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'DETAIL.PUBLISH' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'DETAIL.MAKE_DEFAULT' })).not.toBeInTheDocument();
  });
});

describe('SkillRegistryPage', () => {
  it('creates a skill, publishes its first version and makes it the default', async () => {
    routes({ 'agents/skills': page([]), 'agents/tools': page([]) });
    postMock
      .mockResolvedValueOnce({ data: { id: 'sk-1', name: 'Tagging' } })
      .mockResolvedValueOnce({
        data: { version: '1', instructions: 'Do it', requestedToolIds: [] },
      });
    patchMock.mockResolvedValue({ data: { id: 'sk-1', name: 'Tagging', defaultVersion: '1' } });
    wrap(<SkillRegistryPage />);

    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.CREATE' }));
    await userEvent.type(screen.getByLabelText('REGISTRY.NAME'), 'tagging');
    await userEvent.type(
      screen.getByLabelText('REGISTRY.DESCRIPTION'),
      'Tag assets. Use when asked.'
    );
    await userEvent.type(screen.getByLabelText('REGISTRY.INSTRUCTIONS'), 'Do it');
    await userEvent.click(screen.getByRole('button', { name: 'REGISTRY.CREATE_ACTION' }));

    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toEqual({ ownerScope: 'tenant', name: 'tagging' });
    expect(postMock.mock.calls[1][0]).toBe('agents/skills/sk-1/versions');
    expect(patchMock).toHaveBeenCalledWith('agents/skills/sk-1', { defaultVersion: '1' });
    expect(navigateMock).toHaveBeenCalledWith({
      to: '/workflows/skills/$skillId',
      params: { skillId: 'sk-1' },
    });
  });
});

describe('SkillDetailPage', () => {
  it('shows the requested-tools note and makes a version the default', async () => {
    routes({
      'agents/skills/sk-1': {
        data: {
          id: 'sk-1',
          ownerScope: 'tenant',
          name: 'Tagging',
          status: 'active',
          defaultVersion: '1',
          requestedToolIds: ['t-1'],
        },
      },
      'agents/skills/sk-1/versions': page([
        { version: '2', instructions: 'New', requestedToolIds: [] },
        { version: '1', instructions: 'Old', requestedToolIds: ['t-1'] },
      ]),
      'agents/tools': page([{ id: 't-1', name: 'Get asset' }]),
    });
    patchMock.mockResolvedValue({ data: {} });
    wrap(<SkillDetailPage skillId="sk-1" />);

    expect(await screen.findByText('Old')).toBeInTheDocument();
    expect(screen.getByText('REGISTRY.REQUESTED_TOOLS_NOTE')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'REGISTRY.MAKE_DEFAULT' }));
    await waitFor(() =>
      expect(patchMock).toHaveBeenCalledWith('agents/skills/sk-1', { defaultVersion: '2' })
    );
  });
});
