/** Tools picker and the sign-in card. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const putMock = vi.fn();
const postMock = vi.fn();
const resumeMock = vi.fn().mockResolvedValue(undefined);
vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    put: (...a: unknown[]) => putMock(...a),
    post: (...a: unknown[]) => postMock(...a),
    delete: vi.fn(),
  },
}));
vi.mock('@assistant-ui/react-ag-ui', () => ({ useAgUiSubmitInterruptResponses: () => resumeMock }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));

import { ToolsPicker } from '../ToolsPicker';
import { SignInCard } from '../../parts/SignInCard';
import {
  groupServers,
  nextSelection,
  overLimit,
  serverSwitchState,
  type ChatServer,
} from '../toolSelection';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const tools = (prefix: string, n: number, enabled = true) =>
  Array.from({ length: n }, (_, i) => ({
    toolId: `${prefix}-${i}`,
    displayName: `${prefix} tool ${i}`,
    enabled,
    effectClass: 'read',
  }));

const servers: ChatServer[] = [
  {
    serverId: 'medialake-api',
    displayName: 'Media Lake',
    ownerScope: 'platform',
    enabled: true,
    tools: tools('ml', 2),
  },
  {
    serverId: 'srv-acme',
    displayName: 'Acme',
    ownerScope: 'tenant',
    enabled: true,
    tools: [
      { toolId: 'acme-a', displayName: 'Lookup', enabled: true, effectClass: 'read' },
      { toolId: 'acme-b', displayName: 'Publish', enabled: false, effectClass: 'external-publish' },
    ],
  },
  {
    serverId: 'srv-team',
    displayName: 'Team tools',
    ownerScope: 'team',
    teamId: 't-1',
    teamName: null,
    availability: { status: 'suspended', reason: 'Waiting for review' },
    enabled: false,
    tools: tools('team', 1, false),
  },
];

const selection = { configurationVersion: 3, enabledServerIds: [], disabledServerIds: [] };

function serve(list: ChatServer[] = servers) {
  getMock.mockImplementation(async (url: string) => {
    if (url.endsWith('/options'))
      return { data: { defaultModelProfileId: 'm', models: [], servers: list } };
    if (url.endsWith('/tool-selection')) return { data: selection };
    throw new Error(url);
  });
}

describe('tool selection rules', () => {
  it('a server is on, off or mixed', () => {
    expect(serverSwitchState([{ enabled: true }, { enabled: true }])).toBe('on');
    expect(serverSwitchState([{ enabled: false }])).toBe('off');
    expect(serverSwitchState([{ enabled: true }, { enabled: false }])).toBe('mixed');
  });

  it('an id lands in exactly one list, and a server flip clears its tools', () => {
    const acme = servers[1];
    const toolOff = nextSelection({ ...selection, enabledToolIds: ['acme-a'] }, acme, {
      kind: 'tool',
      toolId: 'acme-a',
      on: false,
    });
    expect(toolOff.enabledToolIds).toEqual([]);
    expect(toolOff.disabledToolIds).toEqual(['acme-a']);
    const serverOn = nextSelection({ ...toolOff, disabledServerIds: ['srv-acme'] }, acme, {
      kind: 'server',
      on: true,
    });
    expect(serverOn.enabledServerIds).toEqual(['srv-acme']);
    expect(serverOn.disabledServerIds).toEqual([]);
    expect(serverOn.disabledToolIds).toEqual([]);
  });

  it('groups by owner scope; teams without a name share one heading', () => {
    expect(groupServers(servers).map((g) => g.label.scope)).toEqual(['platform', 'tenant', 'team']);
  });
});

describe('ToolsPicker', () => {
  beforeEach(() => {
    getMock.mockReset();
    putMock.mockReset();
    postMock.mockReset();
  });

  it('lists the servers by group with tool switches and effect labels', async () => {
    serve();
    wrap(<ToolsPicker sessionId="s-1" />);
    expect(await screen.findByRole('region', { name: 'Platform' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Tenant' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Team' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Publish, external-publish' })).not.toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Acme' })).toBePartiallyChecked();
    // A suspended server is shown with its reason and cannot be changed.
    expect(screen.getByText('Suspended')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Team tools' })).toBeDisabled();
  });

  it('saves a flip with If-Match and only the selection lists', async () => {
    serve();
    putMock.mockResolvedValue({
      data: { ...selection, configurationVersion: 4, disabledToolIds: ['acme-a'] },
    });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Lookup, read' }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    const [url, body, options] = putMock.mock.calls[0];
    expect(url).toBe('agents/sessions/s-1/tool-selection');
    expect(body).toEqual({
      enabledServerIds: [],
      disabledServerIds: [],
      enabledToolIds: [],
      disabledToolIds: ['acme-a'],
    });
    expect(options.headers['If-Match']).toBe('3');
    expect(await screen.findByText('Changes apply from your next message.')).toBeInTheDocument();
  });

  it('refuses a change that would turn on more than 128 tools, naming servers', async () => {
    const big: ChatServer[] = [
      {
        serverId: 'a',
        displayName: 'Big A',
        ownerScope: 'tenant',
        enabled: true,
        tools: tools('a', 100),
      },
      {
        serverId: 'b',
        displayName: 'Big B',
        ownerScope: 'tenant',
        enabled: false,
        tools: tools('b', 40, false),
      },
    ];
    expect(overLimit(big)).toBeNull();
    serve(big);
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('checkbox', { name: 'Big B' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /At most 128 tools.*140.*Big A, Big B/
    );
    expect(putMock).not.toHaveBeenCalled();
  });

  it('shows the latest selection on SELECTION_CONFLICT and offers to apply again', async () => {
    serve();
    putMock.mockRejectedValueOnce({
      code: 'SELECTION_CONFLICT',
      details: { current: { ...selection, configurationVersion: 9 } },
    });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Lookup, read' }));
    expect(
      await screen.findByText('Tool settings changed elsewhere. Showing the latest.')
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Apply my change again' })).toBeInTheDocument();
  });

  it('the server refusing over 128 tools names the servers', async () => {
    serve();
    putMock.mockRejectedValueOnce({
      code: 'LIMIT_EXCEEDED',
      details: { count: 130, max: 128, servers: ['Acme', 'Media Lake'] },
    });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Publish, external-publish' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      /At most 128 tools.*130.*Acme, Media Lake/
    );
  });

  it('a failed save shows an inline error on the row', async () => {
    serve();
    putMock.mockRejectedValueOnce({ code: 'INTERNAL_ERROR' });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Lookup, read' }));
    expect(await screen.findByText("The change wasn't saved.")).toBeInTheDocument();
  });
});

describe('ToolsPicker flips without waiting (latency)', () => {
  beforeEach(() => {
    getMock.mockReset();
    putMock.mockReset();
  });

  it('shows the new state at once, before the save returns', async () => {
    serve();
    let finish: (v: unknown) => void = () => {};
    putMock.mockReturnValue(new Promise((r) => (finish = r)));
    wrap(<ToolsPicker sessionId="s-1" />);
    const lookup = await screen.findByRole('switch', { name: 'Lookup, read' });
    expect(lookup).toBeChecked();
    await userEvent.click(lookup);
    expect(screen.getByRole('switch', { name: 'Lookup, read' })).not.toBeChecked();
    finish({ data: { ...selection, configurationVersion: 4, disabledToolIds: ['acme-a'] } });
    expect(await screen.findByText('Changes apply from your next message.')).toBeInTheDocument();
  });

  it('unlocks the switches when the save returns, not when the list reloads', async () => {
    // The first options read loads the list; the reload after the save never answers.
    let optionsReads = 0;
    getMock.mockImplementation(async (url: string) => {
      if (url.endsWith('/options')) {
        optionsReads += 1;
        if (optionsReads > 1) return new Promise(() => {});
        return { data: { defaultModelProfileId: 'm', models: [], servers } };
      }
      return { data: selection };
    });
    putMock.mockResolvedValue({
      data: { ...selection, configurationVersion: 4, disabledToolIds: ['acme-a'] },
    });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Lookup, read' }));
    await waitFor(() => expect(putMock).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByRole('switch', { name: 'Publish, external-publish' })).toBeEnabled()
    );
  });

  it('puts the switch back when the save fails', async () => {
    serve();
    putMock.mockRejectedValueOnce({ code: 'INTERNAL_ERROR' });
    wrap(<ToolsPicker sessionId="s-1" />);
    await userEvent.click(await screen.findByRole('switch', { name: 'Lookup, read' }));
    expect(await screen.findByText("The change wasn't saved.")).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Lookup, read' })).toBeChecked();
  });
});

describe('SignInCard', () => {
  const consent = {
    id: 'p1',
    type: 'media.consent',
    version: '1.0.0',
    payload: {
      interruptId: 'int-1',
      attemptId: 'att-0',
      connectionId: 'conn-1',
      provider: 'Acme',
      scopes: ['read'],
      url: '/agents/connect/srv-acme',
    },
  };

  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
    resumeMock.mockClear();
    vi.spyOn(window, 'open').mockReturnValue(null);
  });

  it('"Not now" calls nothing', async () => {
    wrap(<SignInCard part={consent} />);
    await userEvent.click(screen.getByRole('button', { name: 'Not now' }));
    expect(postMock).not.toHaveBeenCalled();
    expect(screen.getByText('The answer waits until you connect.')).toBeInTheDocument();
  });

  it('Connect reconnects with a new key and opens the sign-in without opener', async () => {
    postMock.mockResolvedValue({
      data: {
        attemptId: 'att-1',
        connectionId: 'conn-1',
        status: 'ready',
        authorizationUrl: 'https://provider.example.com/authorize',
        expiresAt: '2099-01-01T00:00:00Z',
      },
    });
    wrap(<SignInCard part={consent} />);
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() => expect(window.open).toHaveBeenCalled());
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/connections/conn-1/reconnect');
    expect(body).toEqual({});
    expect(options.headers['Idempotency-Key']).toBeTruthy();
    expect(window.open).toHaveBeenCalledWith(
      'https://provider.example.com/authorize',
      '_blank',
      'noopener,noreferrer'
    );
    expect(await screen.findByText('Waiting for you to finish signing in…')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open sign-in' })).toHaveAttribute(
      'rel',
      'noopener noreferrer'
    );
  });

  it('a completed attempt resumes the run with kind authorization', async () => {
    postMock.mockResolvedValue({
      data: {
        attemptId: 'att-2',
        connectionId: 'conn-1',
        status: 'completed',
        expiresAt: '2099-01-01T00:00:00Z',
      },
    });
    wrap(<SignInCard part={consent} />);
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() =>
      expect(resumeMock).toHaveBeenCalledWith([
        { interruptId: 'int-1', status: 'resolved', payload: { kind: 'authorization' } },
      ])
    );
    expect(screen.getByText('Connected to Acme')).toBeInTheDocument();
  });

  it('ACTOR_MISMATCH says to sign in as the same user, with Try again', async () => {
    postMock.mockRejectedValue({ code: 'ACTOR_MISMATCH' });
    wrap(<SignInCard part={consent} />);
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }));
    expect(
      await screen.findByText('Sign in as the same user who started this.')
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});
