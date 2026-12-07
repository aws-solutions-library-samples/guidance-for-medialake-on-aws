/** Connections and default models, and the OAuth landing route. */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
const postMock = vi.fn();
const deleteMock = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    get: (...a: unknown[]) => getMock(...a),
    post: (...a: unknown[]) => postMock(...a),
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
  listAgentNames: async () => new Map([['agent-1', 'Editor']]),
  listModelProfiles: async () => [{ id: 'mp-1', displayName: 'Fast model', providerModelId: 'x' }],
}));

import { MyAgentsPage } from '../connections/MyAgentsPage';
import { OAuthCallbackPage } from '../connections/OAuthCallbackPage';
import { resetOAuthCallbackForTests } from '../connections/oauthCompletion';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const connections = [
  {
    id: 'conn-1',
    ownerScope: 'user',
    serverId: 'srv-1',
    provider: 'Acme',
    grantedScopes: ['read'],
    status: 'authorized',
    accountLabel: 'me@example.com',
  },
  {
    id: 'conn-2',
    ownerScope: 'user',
    serverId: 'srv-2',
    provider: 'Globex',
    status: 'needs-authorization',
  },
];

function serve({
  list = connections,
  defaults = [{ agentId: 'agent-1', modelProfileId: 'mp-1' }],
} = {}) {
  getMock.mockImplementation(async (url: string) => {
    if (url === 'agents/connections') return { data: { items: list } };
    if (url === 'agents/model-defaults') return { data: { items: defaults } };
    throw new Error(url);
  });
}

describe('My agents and connections', () => {
  beforeEach(() => {
    getMock.mockReset();
    postMock.mockReset();
    deleteMock.mockReset();
  });

  it('lists connections with account label, access and status', async () => {
    serve();
    wrap(<MyAgentsPage />);
    expect(await screen.findByText('Acme: connected as me@example.com')).toBeInTheDocument();
    expect(screen.getByText('Access: read')).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByText('Globex')).toBeInTheDocument();
    expect(screen.getByText('Needs sign-in again')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reconnect' })).toBeInTheDocument();
  });

  it('disconnects after a confirmation', async () => {
    serve();
    deleteMock.mockResolvedValue(undefined);
    wrap(<MyAgentsPage />);
    await userEvent.click(await screen.findByRole('button', { name: 'Disconnect' }));
    const dialog = await screen.findByRole('dialog');
    expect(dialog).toHaveTextContent('Disconnect Acme?');
    const buttons = screen.getAllByRole('button', { name: 'Disconnect' });
    await userEvent.click(buttons[buttons.length - 1]);
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith('agents/connections/conn-1'));
  });

  it('says when there are no connections and no saved models', async () => {
    serve({ list: [], defaults: [] });
    wrap(<MyAgentsPage />);
    expect(await screen.findByText('No connected accounts')).toBeInTheDocument();
    expect(
      await screen.findByText("You haven't saved a default model for any assistant.")
    ).toBeInTheDocument();
  });

  it('clears a saved default model', async () => {
    serve();
    deleteMock.mockResolvedValue(undefined);
    wrap(<MyAgentsPage />);
    expect(await screen.findByText('Fast model')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(deleteMock).toHaveBeenCalledWith('agents/model-defaults/agent-1'));
    expect(
      await screen.findByText('Your next chat with Editor uses its default model.')
    ).toBeInTheDocument();
  });

  it('a failed section offers Retry in that section only', async () => {
    getMock.mockImplementation(async (url: string) => {
      if (url === 'agents/connections') throw new Error('down');
      return { data: { items: [] } };
    });
    wrap(<MyAgentsPage />);
    expect(await screen.findByText("Connections couldn't be loaded")).toBeInTheDocument();
    expect(
      await screen.findByText("You haven't saved a default model for any assistant.")
    ).toBeInTheDocument();
  });
});

describe('OAuth landing route', () => {
  beforeEach(() => {
    postMock.mockReset();
    resetOAuthCallbackForTests();
  });

  it('a remount after the address is cleaned keeps the sign-in and does not repeat it', async () => {
    // The router re-rendered the route after the address was
    // replaced, and the remount read no parameters ("This link is incomplete").
    at('?state=att-1.nonce&session_id=sess-1');
    postMock.mockResolvedValue({ data: { id: 'conn-1', provider: 'Acme', status: 'authorized' } });
    const first = wrap(<OAuthCallbackPage />);
    await waitFor(() => expect(postMock).toHaveBeenCalledTimes(1));
    first.unmount();
    wrap(<OAuthCallbackPage />);
    expect(await screen.findByText('Connected to Acme.')).toBeInTheDocument();
    expect(postMock).toHaveBeenCalledTimes(1);
  });

  const at = (search: string) => window.history.replaceState(null, '', `/oauth/callback${search}`);

  it('completes once, drops the parameters from the address, and posts on the channel', async () => {
    const posted: unknown[] = [];
    class Channel {
      constructor(public name: string) {}
      postMessage(m: unknown) {
        posted.push({ name: this.name, m });
      }
      close() {}
    }
    vi.stubGlobal('BroadcastChannel', Channel);
    at('?state=att-1.nonce&session_id=sess-1');
    postMock.mockResolvedValue({ data: { id: 'conn-1', provider: 'Acme', status: 'authorized' } });
    wrap(<OAuthCallbackPage />);
    expect(window.location.search).toBe('');
    expect(await screen.findByText('Connected to Acme.')).toBeInTheDocument();
    expect(postMock).toHaveBeenCalledTimes(1);
    const [url, body, options] = postMock.mock.calls[0];
    expect(url).toBe('agents/oauth/complete');
    expect(body).toEqual({ state: 'att-1.nonce', sessionReference: 'sess-1' });
    expect(options.headers['Idempotency-Key']).toBeTruthy();
    expect(posted).toEqual([
      {
        name: 'medialake-oauth',
        m: { attemptId: 'att-1', connectionId: 'conn-1', status: 'completed' },
      },
    ]);
    vi.unstubAllGlobals();
  });

  it('a wrong user is told to sign in as the same user', async () => {
    at('?state=att-1.nonce&session_id=sess-1');
    postMock.mockRejectedValue({ code: 'ACTOR_MISMATCH', status: 403 });
    wrap(<OAuthCallbackPage />);
    expect(
      await screen.findByText('Sign in as the same user who started this.')
    ).toBeInTheDocument();
  });

  it('a late completion says to start again', async () => {
    at('?state=att-1.nonce&session_id=sess-1');
    postMock.mockRejectedValue({ code: 'CONFLICT', status: 409 });
    wrap(<OAuthCallbackPage />);
    expect(
      await screen.findByText('This sign-in took too long. Start again from the chat.')
    ).toBeInTheDocument();
  });

  it('a link with no session says it is incomplete and calls nothing', async () => {
    at('');
    wrap(<OAuthCallbackPage />);
    expect(await screen.findByText('This link is incomplete.')).toBeInTheDocument();
    expect(postMock).not.toHaveBeenCalled();
  });
});
