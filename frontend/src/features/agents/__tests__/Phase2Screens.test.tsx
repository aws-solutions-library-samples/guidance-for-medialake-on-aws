/** Deployments (operators), capabilities, skill owner scopes. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const patchMock = vi.fn();
const canMock = vi.fn();

vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<typeof import('@/shared/api')>('@/shared/api');
  return {
    ...actual,
    api: {
      get: (...a: unknown[]) => getMock(...a),
      post: (...a: unknown[]) => postMock(...a),
      patch: (...a: unknown[]) => patchMock(...a),
      put: vi.fn(),
      delete: vi.fn(),
    },
  };
});
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: canMock }) }));
vi.mock('@/utils/logger');
// Main 5d3cf349e: a team is chosen by name from the tenant's teams, not typed as an id.
vi.mock('@/features/settings/teams/api', () => ({
  useTeams: () => ({
    data: [
      { teamId: 'team-a', name: 'Editorial', status: 'active' },
      { teamId: 'team-old', name: 'Disbanded', status: 'deleted' },
    ],
    isLoading: false,
  }),
}));
vi.mock('../components/AgentCostPanel', () => ({ AgentCostPanel: () => null }));

import { AgentDetailPage } from '../components/AgentDetailPage';
import { AgentDeploymentsTab } from '../components/AgentDeploymentsTab';
import { SkillRegistryPage } from '../components/SkillRegistryPage';
import { parseCapabilities, parseTenants, parseWeight } from '../utils/deploymentFields';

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
const dep = (over: Record<string, unknown> = {}) => ({
  id: 'dep-1',
  version: '1',
  runtimeProfileId: 'rp-interface-chat',
  framework: 'strands',
  inbound: 'jwt',
  protocol: 'agui',
  qualifier: 'live',
  region: 'us-east-1',
  weight: 100,
  tenantRouting: [],
  health: 'unknown',
  status: 'active',
  ...over,
});
const version = {
  version: '1',
  instructions: 'x',
  skillRefs: [],
  directToolIds: [],
  supportedModels: { rule: 'all-active-chat-profiles' },
  defaultModelProfileId: 'mp-1',
};

function routes(map: Record<string, unknown>) {
  getMock.mockImplementation(async (url: string) => {
    const path = url.split('?')[0];
    if (!(path in map)) throw Object.assign(new Error(`no ${path}`), { status: 404 });
    return map[path];
  });
}

beforeEach(() => {
  for (const m of [getMock, postMock, patchMock, canMock]) m.mockReset();
});

describe('field parsing', () => {
  it('accepts weights 0 to 100 only', () => {
    expect([parseWeight('0'), parseWeight('100'), parseWeight('101'), parseWeight('5.5')]).toEqual([
      0,
      100,
      null,
      null,
    ]);
  });
  it('splits tenants and capabilities', () => {
    expect(parseTenants('acme, beta acme')).toEqual(['acme', 'beta']);
    expect(parseCapabilities('Summarise, tag.faces summarise')).toEqual(['summarise', 'tag.faces']);
  });
});

describe('deployments', () => {
  it('is hidden from non-operators', async () => {
    canMock.mockReturnValue(false);
    routes({
      'agents/ag-1': {
        data: {
          id: 'ag-1',
          displayName: 'A',
          status: 'active',
          defaultVersion: '1',
          capabilities: [],
        },
      },
      'agents/ag-1/versions': page([version]),
      'agents/ag-1/versions/1': { data: version },
      'agents/skills': page([]),
      'agents/tools': page([]),
    });
    wrap(<AgentDetailPage agentId="ag-1" />);
    await screen.findByText('A');
    expect(screen.queryByRole('tab', { name: 'DETAIL.TAB_DEPLOYMENTS' })).toBeNull();
    expect(canMock).toHaveBeenCalledWith('manage', 'PlatformAgent');
  });

  it('lists deployments with health and routing', async () => {
    routes({
      'agents/ag-1/deployments': page([
        dep(),
        dep({
          id: 'dep-2',
          inbound: 'iam',
          weight: 5,
          tenantRouting: ['acme'],
          health: 'degraded',
        }),
      ]),
    });
    wrap(<AgentDeploymentsTab agentId="ag-1" versions={[version as never]} />);
    const table = await screen.findByRole('table');
    const rows = within(table).getAllByRole('row');
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText('DEPLOYMENTS.HEALTH_UNKNOWN')).toBeTruthy();
    expect(within(rows[1]).getByText('DEPLOYMENTS.ALL_TENANTS')).toBeTruthy();
    expect(within(rows[2]).getByText('acme')).toBeTruthy();
    expect(within(rows[2]).getByText('DEPLOYMENTS.HEALTH_DEGRADED')).toBeTruthy();
  });

  it('asks for a version before there is one', () => {
    wrap(<AgentDeploymentsTab agentId="ag-1" versions={[]} />);
    expect(screen.getByText('DEPLOYMENTS.NO_VERSION')).toBeTruthy();
  });

  it('patches weight and routing, and refuses a bad weight', async () => {
    routes({ 'agents/ag-1/deployments': page([dep()]) });
    patchMock.mockResolvedValue({ data: dep({ weight: 20 }) });
    wrap(<AgentDeploymentsTab agentId="ag-1" versions={[version as never]} />);
    await userEvent.click(await screen.findByRole('button', { name: 'DEPLOYMENTS.EDIT' }));
    const dialog = await screen.findByRole('dialog');
    const weight = within(dialog).getByLabelText('DEPLOYMENTS.WEIGHT');
    await userEvent.clear(weight);
    await userEvent.type(weight, '300');
    expect(within(dialog).getByRole('alert').textContent).toBe('DEPLOYMENTS.WEIGHT_INVALID');
    expect(within(dialog).getByRole('button', { name: 'DETAIL.SAVE' })).toHaveProperty(
      'disabled',
      true
    );
    await userEvent.clear(weight);
    await userEvent.type(weight, '20');
    await userEvent.type(within(dialog).getByLabelText('DEPLOYMENTS.ROUTING'), 'acme');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.SAVE' }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(patchMock.mock.calls[0]).toEqual([
      'agents/ag-1/deployments/dep-1',
      { weight: 20, tenantRouting: ['acme'] },
    ]);
  });

  it('confirms before retiring', async () => {
    routes({ 'agents/ag-1/deployments': page([dep()]) });
    patchMock.mockResolvedValue({ data: dep({ status: 'retired' }) });
    wrap(<AgentDeploymentsTab agentId="ag-1" versions={[version as never]} />);
    await userEvent.click(await screen.findByRole('button', { name: 'DEPLOYMENTS.EDIT' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DEPLOYMENTS.RETIRE' }));
    expect(patchMock).not.toHaveBeenCalled();
    expect(within(dialog).getByText('DEPLOYMENTS.RETIRE_CONFIRM')).toBeTruthy();
    await userEvent.click(within(dialog).getByRole('button', { name: 'DEPLOYMENTS.RETIRE' }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(patchMock.mock.calls[0][1]).toEqual({ status: 'retired' });
  });
});

describe('capabilities', () => {
  it('saves capabilities without a rename', async () => {
    canMock.mockReturnValue(false);
    routes({
      'agents/ag-1': {
        data: {
          id: 'ag-1',
          displayName: 'A',
          status: 'active',
          defaultVersion: '1',
          capabilities: ['tag'],
        },
      },
      'agents/ag-1/versions': page([version]),
      'agents/ag-1/versions/1': { data: version },
      'agents/skills': page([]),
      'agents/tools': page([]),
    });
    patchMock.mockResolvedValue({ data: {} });
    wrap(<AgentDetailPage agentId="ag-1" />);
    await userEvent.click(await screen.findByRole('button', { name: 'DETAIL.RENAME' }));
    const dialog = await screen.findByRole('dialog');
    const caps = within(dialog).getByLabelText('DETAIL.CAPABILITIES');
    expect((caps as HTMLInputElement).value).toBe('tag');
    await userEvent.type(caps, ', Summarise');
    await userEvent.click(within(dialog).getByRole('button', { name: 'DETAIL.SAVE' }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(patchMock.mock.calls[0]).toEqual([
      'agents/ag-1',
      { capabilities: ['tag', 'summarise'] },
    ]);
  });
});

describe('owner scopes', () => {
  it('creates a team skill with the team chosen by name', async () => {
    routes({ 'agents/skills': page([]), 'agents/tools': page([]) });
    postMock.mockImplementation(async (url: string) =>
      url === 'agents/skills'
        ? { data: { id: 'sk-1', name: 'S', ownerScope: 'team', requestedToolIds: [] } }
        : { data: { version: '1' } }
    );
    patchMock.mockResolvedValue({ data: { id: 'sk-1', ownerScope: 'team' } });
    wrap(<SkillRegistryPage />);
    await userEvent.click(await screen.findByRole('button', { name: 'REGISTRY.CREATE' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByLabelText('REGISTRY.NAME'), 's');
    await userEvent.type(
      within(dialog).getByLabelText('REGISTRY.DESCRIPTION'),
      'Does it. Use when asked.'
    );
    await userEvent.type(within(dialog).getByLabelText('REGISTRY.INSTRUCTIONS'), 'Do it');
    await userEvent.click(within(dialog).getByRole('button', { name: /REGISTRY.OWNER/ }));
    await userEvent.click(await screen.findByRole('option', { name: 'REGISTRY.ORIGIN_TEAM' }));
    const create = within(dialog).getByRole('button', { name: 'REGISTRY.CREATE_ACTION' });
    expect(create).toHaveProperty('disabled', true); // no team id yet
    expect(within(dialog).queryByLabelText('REGISTRY.TEAM_ID')).toBeNull();
    await userEvent.click(within(dialog).getByRole('button', { name: /TEAM_PICKER.LABEL/ }));
    expect(screen.queryByRole('option', { name: 'Disbanded' })).toBeNull();
    await userEvent.click(await screen.findByRole('option', { name: 'Editorial' }));
    await userEvent.click(create);
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    expect(postMock.mock.calls[0][1]).toEqual({ ownerScope: 'team', name: 's', teamId: 'team-a' });
  });

  it('shows a readable owner on each skill', async () => {
    routes({
      'agents/skills': page([
        {
          id: 's1',
          name: 'Mine',
          ownerScope: 'user',
          defaultVersion: '1',
          requestedToolIds: [],
          status: 'active',
        },
      ]),
      'agents/tools': page([]),
    });
    wrap(<SkillRegistryPage />);
    expect(await screen.findByText(/REGISTRY.ORIGIN_USER/)).toBeTruthy();
  });
});
