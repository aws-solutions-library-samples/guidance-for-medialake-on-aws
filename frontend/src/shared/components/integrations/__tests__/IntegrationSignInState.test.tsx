/**
 * IntegrationSignInState: an OAuth integration's sign-in, and Connect / Reconnect.
 * The sign-in opens in a new tab by default (a form the person is filling stays), and
 * only an https authorize address is followed.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

const integration = vi.hoisted(() => ({ current: undefined as unknown }));
const start = vi.hoisted(() => vi.fn());
vi.mock('@/features/integrations/api', () => ({
  useIntegration: () => ({ data: integration.current, refetch: vi.fn(), isFetching: false }),
  useStartOAuthSignIn: () => ({ mutate: start, isPending: false }),
}));

const toastError = vi.hoisted(() => vi.fn());
vi.mock('@/shared/toast', () => ({ toast: { error: toastError, success: vi.fn() } }));

import { IntegrationSignInState } from '../IntegrationSignInState';

const oauth = (status?: string, login?: string) => ({
  integrationId: 'int-box',
  authMethod: 'oauth2_authorization_code',
  oauthState: status
    ? { authorizationStatus: status, account: login ? { id: '1', login } : undefined }
    : undefined,
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

describe('IntegrationSignInState', () => {
  it('renders nothing for an integration that does not sign in through its provider', () => {
    integration.current = { integrationId: 'int-1', authMethod: 'api_key' };
    const { container } = render(<IntegrationSignInState integrationId="int-1" />);
    expect(container.innerHTML).toBe('');
  });

  it('shows who is signed in, with no action', () => {
    integration.current = oauth('authorized', 'user@example.com');
    render(<IntegrationSignInState integrationId="int-box" />);
    expect(
      screen.getByText('DETAIL.CONNECTED_AS:{"login":"user@example.com"}')
    ).toBeInTheDocument();
    expect(screen.queryByText('ACTIONS.CONNECT')).not.toBeInTheDocument();
  });

  it('offers Reconnect once the sign-in is lost', () => {
    integration.current = oauth('lost');
    render(<IntegrationSignInState integrationId="int-box" />);
    expect(screen.getByText('DETAIL.AUTHORIZATION_LOST')).toBeInTheDocument();
    expect(screen.getByText('ACTIONS.RECONNECT')).toBeInTheDocument();
  });

  it('opens the provider in a new tab', async () => {
    const tab = { opener: {}, location: { href: '' }, close: vi.fn() };
    vi.stubGlobal(
      'open',
      vi.fn(() => tab)
    );
    start.mockImplementation((_vars, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ authorizeUrl: 'https://account.example.com/authorize?state=x' })
    );
    integration.current = oauth();
    const user = userEvent.setup();
    render(<IntegrationSignInState integrationId="int-box" />);

    await user.click(screen.getByText('ACTIONS.CONNECT'));

    expect(start).toHaveBeenCalledWith({ id: 'int-box' }, expect.anything());
    expect(tab.opener).toBeNull();
    expect(tab.location.href).toBe('https://account.example.com/authorize?state=x');
  });

  it('refuses a non-https authorize address', async () => {
    const tab = { opener: {}, location: { href: '' }, close: vi.fn() };
    vi.stubGlobal(
      'open',
      vi.fn(() => tab)
    );
    start.mockImplementation((_vars, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ authorizeUrl: 'http://account.example.com/authorize' })
    );
    integration.current = oauth();
    const user = userEvent.setup();
    render(<IntegrationSignInState integrationId="int-box" />);

    await user.click(screen.getByText('ACTIONS.CONNECT'));

    expect(tab.location.href).toBe('');
    expect(tab.close).toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledWith('ERRORS.CONNECT_FAILED');
  });
});
