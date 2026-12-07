/** The MCP server grid and wizard, the policy form and the approvals. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const putMock = vi.fn();
const deleteMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    post: (...a: unknown[]) => postMock(...a),
    put: (...a: unknown[]) => putMock(...a),
    delete: (...a: unknown[]) => deleteMock(...a),
  },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: () => true }) }));
vi.mock('@/features/agents/api/agentsApi', () => ({
  listAllAgents: async () => [],
  listTools: async () => [],
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
  // No router here: in-app links render as plain anchors.
  useRouter: () => undefined,
}));

import { McpServerGrid } from '../servers/McpServerGrid';
import { McpServerWizard } from '../servers/McpServerWizard';
import { AgentPolicyForm } from '../policy/AgentPolicyForm';
import {
  PendingActionsList,
  ServerApprovals,
  TeamAgentToolsSection,
} from '../management/ManagementPages';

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
  ownerScope: 'tenant',
  displayName: 'Acme',
  endpoint: 'https://mcp.example.com/mcp',
  approvalStatus: 'pending',
  riskTier: 'low',
  status: 'available',
  health: 'healthy',
  validationReport: {},
  credentialProfile: { kind: 'none' },
};

const policy = {
  policyVersion: 4,
  userServersAllowed: false,
  teamServersAllowed: false,
  userSkillsAllowed: false,
  teamSkillsAllowed: false,
  serverApprovalDefaults: {},
  approvalRequiredActions: ['write'],
  allowedModelProfileIds: null,
  catalogueEnablements: [],
  uiActionModes: {},
  memoryEnabled: true,
  pauseOnUnattended: true,
  externalClients: { enabled: false, allowedToolIds: [], allowedAgentIds: [] },
};

beforeEach(() => {
  getMock.mockReset();
  postMock.mockReset();
  putMock.mockReset();
  deleteMock.mockReset();
});

describe('McpServerGrid', () => {
  it('lists servers with status and approval, and approves with a new key', async () => {
    getMock.mockResolvedValue({ data: { items: [server] } });
    postMock.mockResolvedValue({ data: server });
    wrap(<McpServerGrid ownerScope="tenant" canManage canAdd />);
    expect(await screen.findByText('Acme')).toBeInTheDocument();
    expect(screen.getByText('Pending approval')).toBeInTheDocument();
    expect(getMock).toHaveBeenCalledWith('agents/mcp-servers?ownerScope=tenant');
    await userEvent.click(screen.getByRole('button', { name: 'Actions' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Approve' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/mcp-servers/srv-1/approve');
    expect(body).toEqual({ decision: 'approve' });
    expect(options.headers['Idempotency-Key']).toBeTruthy();
  });

  it('says when there are no servers', async () => {
    getMock.mockResolvedValue({ data: { items: [] } });
    wrap(<McpServerGrid ownerScope="tenant" canManage canAdd={false} />);
    expect(await screen.findByText('No MCP servers yet')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add MCP server' })).toBeNull();
  });
});

describe('McpServerWizard', () => {
  it('needs an https endpoint, registers, and shows the checks result', async () => {
    postMock.mockResolvedValue({ data: { ...server, status: 'validating' } });
    getMock.mockResolvedValue({
      data: { ...server, status: 'available', approvalStatus: 'pending' },
    });
    wrap(<McpServerWizard ownerScope="tenant" onClose={() => undefined} />);
    await userEvent.type(screen.getByLabelText('Name'), 'Acme');
    const endpoint = screen.getByLabelText('Server address (https://…/mcp)');
    await userEvent.type(endpoint, 'http://insecure.example.com');
    await userEvent.tab();
    expect(screen.getByText('Enter an https:// address.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    await userEvent.clear(endpoint);
    await userEvent.type(endpoint, 'https://mcp.example.com/mcp');
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await userEvent.click(screen.getByRole('button', { name: 'Add and check' }));
    await waitFor(() => expect(postMock).toHaveBeenCalled());
    const [url, body] = postMock.mock.calls[0];
    expect(url).toBe('agents/mcp-servers');
    expect(body).toEqual({
      ownerScope: 'tenant',
      displayName: 'Acme',
      endpoint: 'https://mcp.example.com/mcp',
      credentialProfile: { kind: 'none' },
    });
    expect(
      await screen.findByText(
        'Added. It waits for approval before anyone can use it.',
        {},
        { timeout: 8000 }
      )
    ).toBeInTheDocument();
  }, 15000);

  it('a 403 says the user cannot add servers here', async () => {
    postMock.mockRejectedValue({ status: 403 });
    wrap(<McpServerWizard ownerScope="user" onClose={() => undefined} />);
    await userEvent.type(screen.getByLabelText('Name'), 'Mine');
    await userEvent.type(
      screen.getByLabelText('Server address (https://…/mcp)'),
      'https://mcp.example.com/mcp'
    );
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await userEvent.click(screen.getByRole('button', { name: 'Add and check' }));
    expect(await screen.findByText("You can't add servers here.")).toBeInTheDocument();
  });
});

describe('AgentPolicyForm', () => {
  function serve() {
    getMock.mockImplementation(async (url: string) => {
      if (url === 'agents/policy') return { data: policy };
      if (url === 'agents/ui-actions')
        return { data: { items: [{ actionKey: 'navigate', defaultMode: 'auto' }] } };
      throw new Error(url);
    });
  }

  it('saves only the changed fields with If-Match', async () => {
    serve();
    putMock.mockResolvedValue({ data: { ...policy, policyVersion: 5, userServersAllowed: true } });
    wrap(<AgentPolicyForm />);
    const save = await screen.findByRole('button', { name: 'Save' });
    expect(save).toBeDisabled();
    await userEvent.click(
      screen.getByRole('switch', { name: 'Users may add their own MCP servers' })
    );
    await waitFor(() => expect(save).toBeEnabled());
    await userEvent.click(save);
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    const [url, body, options] = putMock.mock.calls[0];
    expect(url).toBe('agents/policy');
    expect(body).toEqual({ userServersAllowed: true });
    expect(options.headers['If-Match']).toBe('4');
  });

  it('keeps the edits on POLICY_CONFLICT and offers Reload latest', async () => {
    serve();
    putMock.mockRejectedValue({ code: 'POLICY_CONFLICT' });
    wrap(<AgentPolicyForm />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Teams may add MCP servers' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(
      await screen.findByText("Someone else saved the policy. Your changes aren't saved yet.")
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reload latest' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Teams may add MCP servers' })).toBeChecked();
  });
});

describe('Approvals and team tools', () => {
  it('a retired server waits for no approval', async () => {
    getMock.mockResolvedValue({
      data: {
        items: [{ ...server, id: 'srv-old', displayName: 'Old', status: 'retired' }, server],
      },
    });
    wrap(<ServerApprovals ownerScope="tenant" />);
    expect(await screen.findByText('Acme')).toBeInTheDocument();
    expect(screen.queryByText('Old')).toBeNull();
  });

  it('lists pending actions with a link to their interrupt page', async () => {
    getMock.mockResolvedValue({
      data: {
        items: [
          {
            id: 'act-1',
            runId: 'run-1',
            toolRef: 'medialake-api___update_asset_details',
            effectClass: 'write',
            summary: 'Tag 3 assets',
            approvalStatus: 'pending',
            status: 'awaiting-approval',
            createdAt: '2026-11-04T00:00:00Z',
          },
        ],
      },
    });
    wrap(<PendingActionsList />);
    expect(await screen.findByText('Tag 3 assets')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Review' })).toHaveAttribute(
      'href',
      '/interrupts/act-1'
    );
    expect(getMock).toHaveBeenCalledWith('agents/actions?status=pending');
  });

  it('a team section under a tenant that allows no team servers shows the notice and no Add', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url === 'agents/policy') return { data: policy };
      return { data: { items: [] } };
    });
    wrap(<TeamAgentToolsSection teamId="team-1" isTeamAdmin />);
    expect(
      await screen.findByText("Your tenant doesn't allow team MCP servers yet.")
    ).toBeInTheDocument();
    const section = screen.getByRole('region', { name: 'Agent tools' });
    expect(within(section).queryByRole('button', { name: 'Add MCP server' })).toBeNull();
    expect(await screen.findByText('This team has no agent tools yet.')).toBeInTheDocument();
  });
});
