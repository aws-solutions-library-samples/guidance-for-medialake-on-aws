/** Server assignment, secret replacement and the external-clients fields (UI completion). */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const putMock = vi.fn();
const patchMock = vi.fn();
const deleteMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    post: (...a: unknown[]) => postMock(...a),
    put: (...a: unknown[]) => putMock(...a),
    patch: (...a: unknown[]) => patchMock(...a),
    delete: (...a: unknown[]) => deleteMock(...a),
  },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('@/features/agents/api/agentsApi', () => ({
  listItemAssignments: async (itemType: string, itemId: string) =>
    (await getMock(`agents/assignments?itemType=${itemType}&itemId=${itemId}&pageSize=100`)).data
      .items,
  listAllAgents: async () => [
    {
      id: 'agent-1',
      displayName: 'Interface',
      status: 'active',
      defaultVersion: '1',
      systemManaged: true,
    },
    {
      id: 'agent-2',
      displayName: 'Tagger',
      status: 'active',
      defaultVersion: '1',
      systemManaged: false,
    },
  ],
  listTools: async () => [
    {
      id: 'medialake-api___search_assets',
      serverId: 'medialake-api',
      name: 'search_assets',
      status: 'active',
    },
  ],
}));

import { ServerAssignments } from '../servers/ServerAssignments';
import { ReplaceSecretButton } from '../servers/ReplaceSecretDialog';
import { AgentPolicyForm } from '../policy/AgentPolicyForm';
import { ServerRowActions } from '../servers/McpServerGrid';
import { PLUGIN_PERMISSIONS } from '../policy/pluginTools';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const server = {
  id: 'srv-1',
  ownerScope: 'tenant' as const,
  displayName: 'Acme',
  endpoint: 'https://mcp.example.com/mcp',
  approvalStatus: 'approved' as const,
  status: 'available' as const,
  credentialProfile: { kind: 'api-key' as const, apiKeySetAt: '2026-11-01T00:00:00Z' },
};

beforeEach(() => {
  [getMock, postMock, putMock, patchMock, deleteMock].forEach((m) => m.mockReset());
});

describe('ServerAssignments', () => {
  it('lists the assistants a server is assigned to and assigns another', async () => {
    getMock.mockImplementation(async (url: string) =>
      url.startsWith('agents/assignments?itemType=server&itemId=srv-1')
        ? {
            data: {
              items: [
                {
                  id: 'asg-1',
                  agentId: 'agent-1',
                  itemType: 'server',
                  itemId: 'srv-1',
                  scope: 'tenant',
                },
              ],
            },
          }
        : { data: { items: [] } }
    );
    postMock.mockResolvedValue({ data: {} });
    wrap(<ServerAssignments server={server} canManage />);
    expect(await screen.findByText('Interface')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Unassign' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /^Assistant/ }));
    await userEvent.click(await screen.findByRole('option', { name: 'Tagger' }));
    await userEvent.click(screen.getByRole('button', { name: 'Assign' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/assignments');
    expect(body).toEqual({
      agentId: 'agent-2',
      itemType: 'server',
      itemId: 'srv-1',
      scope: 'tenant',
    });
    expect(options.headers['Idempotency-Key']).toBeTruthy();
  });

  it('says no assignment is needed for a personal server', () => {
    wrap(<ServerAssignments server={{ ...server, ownerScope: 'user' }} canManage />);
    expect(screen.getByText(/no assignment is needed/)).toBeInTheDocument();
  });
});

describe('ReplaceSecretButton', () => {
  it('sends a new API key through PATCH and clears it', async () => {
    patchMock.mockResolvedValue({ data: server });
    wrap(<ReplaceSecretButton server={server} />);
    await userEvent.click(screen.getByRole('button', { name: 'Replace key' }));
    await userEvent.type(screen.getByLabelText('API key'), 'k-123');
    await userEvent.click(screen.getByRole('button', { name: 'Replace' }));
    await waitFor(() => expect(patchMock).toHaveBeenCalled());
    expect(patchMock.mock.calls[0]).toEqual([
      'agents/mcp-servers/srv-1',
      { credentialProfile: { apiKey: 'k-123' } },
    ]);
    expect(await screen.findByText('Replaced. The server is checked again.')).toBeInTheDocument();
  });

  it('shows nothing for a server without a secret', () => {
    wrap(<ReplaceSecretButton server={{ ...server, credentialProfile: { kind: 'none' } }} />);
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('Retiring a server', () => {
  it('says how many assistants it is removed from', async () => {
    getMock.mockImplementation(async (url: string) =>
      url.startsWith('agents/assignments?itemType=server&itemId=srv-1')
        ? {
            data: {
              items: [
                {
                  id: 'a1',
                  agentId: 'agent-1',
                  itemType: 'server',
                  itemId: 'srv-1',
                  scope: 'tenant',
                },
                {
                  id: 'a2',
                  agentId: 'agent-2',
                  itemType: 'server',
                  itemId: 'srv-1',
                  scope: 'tenant',
                },
                {
                  id: 'a3',
                  agentId: 'agent-3',
                  itemType: 'server',
                  itemId: 'srv-1',
                  scope: 'tenant',
                },
              ],
            },
          }
        : { data: { items: [] } }
    );
    wrap(<ServerRowActions server={server} canManage />);
    await userEvent.click(screen.getByRole('button', { name: /Actions|More/ }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Retire' }));
    expect(await screen.findByText('This also removes it from 3 assistants.')).toBeInTheDocument();
  });
});

describe('External clients fields', () => {
  it('saves the allowed tools and assistants with the switch', async () => {
    const policy = {
      policyVersion: 2,
      userServersAllowed: false,
      teamServersAllowed: false,
      approvalRequiredActions: [],
      allowedModelProfileIds: null,
      memoryEnabled: true,
      externalClients: { enabled: false, allowedToolIds: [], allowedAgentIds: [] },
    };
    getMock.mockImplementation(async (url: string) =>
      url === 'agents/policy' ? { data: policy } : { data: { items: [] } }
    );
    putMock.mockResolvedValue({ data: { ...policy, policyVersion: 3 } });
    wrap(<AgentPolicyForm />);
    await userEvent.click(
      await screen.findByRole('switch', { name: 'Claude, Kiro and other MCP clients may connect' })
    );
    // The plugin's tools are preselected the first time it is turned on (merge 5).
    expect(await screen.findByRole('checkbox', { name: 'search_assets' })).toBeChecked();
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Tagger' }));
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    expect(putMock.mock.calls[0][1]).toEqual({
      externalClients: {
        enabled: true,
        allowedToolIds: ['medialake-api___search_assets'],
        allowedAgentIds: ['agent-2'],
        // The plugin's permissions, preselected as the cap on first enable (merge 5).
        permissionCap: [...PLUGIN_PERMISSIONS],
      },
    });
  });
});

describe('ServerFirstSignIn (user-delegated server)', () => {
  const waiting = {
    ...server,
    credentialProfile: { kind: 'user-delegated' as const, provider: 'Acme ID' },
    status: 'failed-validation' as const,
    validationReport: { reasons: ['authorization-pending'] },
  };

  it('asks for the link with a new key and opens it without opener', async () => {
    postMock.mockResolvedValue({
      data: {
        status: 'pending',
        authorizationUrl: 'https://agentcore.example.com/authorize?request_uri=x',
        expiresAt: '2099-01-01T00:00:00Z',
      },
    });
    const open = vi.spyOn(window, 'open').mockReturnValue(null);
    const { ServerFirstSignIn } = await import('../servers/ServerFirstSignIn');
    wrap(<ServerFirstSignIn server={waiting} canEdit />);
    expect(screen.getByText('This server needs a first sign-in')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => expect(open).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/mcp-servers/srv-1/authorize');
    expect(body).toEqual({});
    expect(options.headers['Idempotency-Key']).toBeTruthy();
    expect(open).toHaveBeenCalledWith(
      'https://agentcore.example.com/authorize?request_uri=x',
      '_blank',
      'noopener,noreferrer'
    );
    expect(await screen.findByRole('link', { name: 'Open sign-in' })).toHaveAttribute(
      'rel',
      'noopener noreferrer'
    );
  });

  it('shows nothing for a server that does not wait for a sign-in', async () => {
    const { ServerFirstSignIn } = await import('../servers/ServerFirstSignIn');
    wrap(<ServerFirstSignIn server={server} canEdit />);
    expect(screen.queryByText('This server needs a first sign-in')).toBeNull();
  });

  it('without the right to edit, says who can sign in', async () => {
    const { ServerFirstSignIn } = await import('../servers/ServerFirstSignIn');
    wrap(<ServerFirstSignIn server={waiting} canEdit={false} />);
    expect(screen.getByText('Ask whoever manages this server to sign in.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
  });
});
