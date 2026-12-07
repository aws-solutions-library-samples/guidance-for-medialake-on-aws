/** Settings → AI assistants on the Agent Fabric. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import fs from 'node:fs';
import path from 'node:path';

const getMock = vi.fn();
const putMock = vi.fn();
const canMock = vi.fn(() => false);

vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    put: (...a: unknown[]) => putMock(...a),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));
vi.mock('@/authorization', () => ({ usePermission: () => ({ can: canMock }) }));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, to }: { children: React.ReactNode; to: string }) => (
    <a href={to}>{children}</a>
  ),
}));
vi.mock('../api/useMcpAccess', () => ({
  useMcpAccess: () => ({
    isLoading: false,
    data: {
      enabled: true,
      mcpUrl: 'https://ml.example/mcp',
      pluginZipUrl: 'https://ml.example/downloads/media-lake-claude-plugin.zip',
    },
  }),
}));
const toolsGate = { wait: Promise.resolve() };
vi.mock('@/features/agents/api/agentsApi', () => ({
  listTools: async () => {
    await toolsGate.wait;
    return ['search_assets', 'get_asset', 'invoke_model', 'get_playback'].map((n) => ({
      id: `medialake-api___${n}`,
      serverId: 'medialake-api',
      name: n,
      status: 'active',
    }));
  },
  listAllAgents: async () => [],
}));

import { AiAssistantsPanel } from '../components/AiAssistantsPanel';
import { AgentPolicyForm } from '@/features/agents/policy/AgentPolicyForm';
import { PLUGIN_PERMISSIONS, PLUGIN_TOOL_IDS } from '@/features/agents/policy/pluginTools';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const policy = (enabled: boolean, allowedToolIds: string[] = []) => ({
  data: {
    policyVersion: 2,
    userServersAllowed: false,
    teamServersAllowed: false,
    approvalRequiredActions: [],
    allowedModelProfileIds: null,
    memoryEnabled: true,
    externalClients: { enabled, allowedToolIds, allowedAgentIds: [] },
  },
});

beforeEach(() => {
  getMock.mockReset();
  putMock.mockReset();
  canMock.mockReset().mockReturnValue(false);
});

describe('the AI assistants page', () => {
  it('says when the tenant has not turned MCP clients on', async () => {
    getMock.mockResolvedValue(policy(false));
    wrap(<AiAssistantsPanel />);
    expect(
      await screen.findByText(/has not turned on access for Claude and other MCP clients/)
    ).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Turn it on/ })).toBeNull();
  });

  it('links an administrator to the switch', async () => {
    canMock.mockReturnValue(true);
    getMock.mockResolvedValue(policy(false));
    wrap(<AiAssistantsPanel />);
    const link = await screen.findByRole('link', { name: /Turn it on/ });
    expect(link).toHaveAttribute('href', '/settings/agents');
  });

  it('says how many tools are allowed when it is on', async () => {
    getMock.mockResolvedValue(
      policy(true, ['medialake-api___search_assets', 'medialake-api___get_asset'])
    );
    wrap(<AiAssistantsPanel />);
    expect(
      await screen.findByText(/MCP clients are on for your tenant: 2 tools/)
    ).toBeInTheDocument();
  });

  it('still offers the plugin when the policy cannot be read', async () => {
    getMock.mockRejectedValue(Object.assign(new Error('no'), { status: 403 }));
    wrap(<AiAssistantsPanel />);
    expect(await screen.findByText(/Your tenant administrator decides/)).toBeInTheDocument();
    expect(screen.getByText('https://ml.example/mcp')).toBeInTheDocument();
  });
});

describe('the external clients switch', () => {
  it('preselects the plugin tools the first time it is turned on', async () => {
    getMock.mockImplementation(async (url: string) =>
      url === 'agents/policy' ? policy(false) : { data: { items: [] } }
    );
    putMock.mockResolvedValue(policy(true));
    wrap(<AgentPolicyForm />);
    await userEvent.click(
      await screen.findByRole('switch', { name: 'Claude, Kiro and other MCP clients may connect' })
    );
    expect(await screen.findByRole('checkbox', { name: 'search_assets' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'invoke_model' })).not.toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    const sent = putMock.mock.calls[0][1].externalClients.allowedToolIds as string[];
    expect(sent.sort()).toEqual(
      [
        'medialake-api___get_asset',
        'medialake-api___get_playback',
        'medialake-api___search_assets',
      ].sort()
    );
    // Without a cap an external run holds only agents:invoke, so the plugin's
    // permissions are preselected as the cap too (still intersected with the user's).
    expect(putMock.mock.calls[0][1].externalClients.permissionCap).toEqual([...PLUGIN_PERMISSIONS]);
  });

  it('preselects the plugin tools even before the tool list has loaded', async () => {
    // Found on dev: an administrator who clicks the switch at once got no tools ticked.
    let release!: () => void;
    toolsGate.wait = new Promise<void>((r) => (release = r));
    getMock.mockImplementation(async (url: string) =>
      url === 'agents/policy' ? policy(false) : { data: { items: [] } }
    );
    putMock.mockResolvedValue(policy(true));
    wrap(<AgentPolicyForm />);
    await userEvent.click(
      await screen.findByRole('switch', { name: 'Claude, Kiro and other MCP clients may connect' })
    );
    release();
    toolsGate.wait = Promise.resolve();
    expect(await screen.findByRole('checkbox', { name: 'search_assets' })).toBeChecked();
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    expect(
      [...(putMock.mock.calls[0][1].externalClients.allowedToolIds as string[])].sort()
    ).toEqual([...PLUGIN_TOOL_IDS].sort());
  });

  it('keeps an administrator choice made before', async () => {
    getMock.mockImplementation(async (url: string) =>
      url === 'agents/policy'
        ? policy(false, ['medialake-api___get_asset'])
        : { data: { items: [] } }
    );
    wrap(<AgentPolicyForm />);
    await userEvent.click(
      await screen.findByRole('switch', { name: 'Claude, Kiro and other MCP clients may connect' })
    );
    expect(await screen.findByRole('checkbox', { name: 'get_asset' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'search_assets' })).not.toBeChecked();
  });
});

describe('the plugin tool list', () => {
  it('is every Media Lake tool the plugin skills name, minus the agent-run tools', () => {
    const skills = path.resolve(
      path.dirname(new URL(import.meta.url).pathname),
      '../../../../../../extensions/claude-plugin/media-lake/skills'
    );
    const named = new Set<string>();
    for (const dir of fs.readdirSync(skills)) {
      const text = fs.readFileSync(path.join(skills, dir, 'SKILL.md'), 'utf8');
      for (const m of text.matchAll(/medialake-api___([a-z_]+)/g))
        named.add(`medialake-api___${m[1]}`);
    }
    for (const always of ['start_agent_run', 'get_agent_run', 'respond_to_agent_run'])
      named.delete(`medialake-api___${always}`);
    expect([...PLUGIN_TOOL_IDS].sort()).toEqual([...named].sort());
  });
});
