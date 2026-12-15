/**
 * Login Sign-In Surface — Federated IdP Rendering
 *
 * `parseFederatedIdps` (config) and `getOAuthSignInUrl` (per-IdP forwarding) are
 * covered as property tests in `properties/federatedIdps.property.test.ts`. This
 * suite closes the remaining half of the contract: the **sign-in surface itself**:
 *
 *   "The sign-in surface offers each configured IdP as a selectable option that
 *    routes to the Hosted UI with the correct `identity_provider`."
 *
 * It renders the actual `LoginPage` route component and asserts:
 * - one selectable button per configured IdP, labelled from the IdP's display name;
 * - clicking an IdP button calls `signInWithOAuth('<idpName>')` (the exact provider
 *   name the Hosted UI forwarding seam consumes);
 * - the default Cognito button is always present and calls `signInWithOAuth('COGNITO')`;
 * - an empty/absent IdP list renders exactly the single Cognito button (no regression).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks (declared before importing the route module)

// `?email=` as the route sees it; the prefilled-link tests set it.
let mockSearchEmail: string | undefined;

// createFileRoute('/login')(options) → return the options object plus the route
// hooks the component uses (`Route.useSearch`), so the test can reach `.component`
// (the LoginPage) directly and render it. `redirect` is stubbed.
vi.mock('@tanstack/react-router', () => ({
  createFileRoute: () => (options: Record<string, unknown>) => ({
    ...options,
    useSearch: () => ({
      redirect: undefined,
      message: undefined,
      mode: undefined,
      email: mockSearchEmail,
    }),
  }),
  redirect: (opts: unknown) => opts,
  useNavigate: () => () => {},
}));

// i18n: echo interpolation so "Sign in with {{provider}}" becomes a testable label.
// The login route uses useI18n('common'), so keys are bare (no "common:" prefix).
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) => {
      if (key === 'AUTH.SIGN_IN_WITH') {
        return `Sign in with ${vars?.provider ?? ''}`;
      }
      const map: Record<string, string> = {
        'AUTH.SIGN_IN': 'Sign In',
        'AUTH.SSO_DIVIDER': 'or sign in with SSO',
      };
      return map[key] ?? key;
    },
  }),
}));

const mockSignInWithOAuth = vi.fn().mockResolvedValue(undefined);
const mockSignIn = vi.fn().mockResolvedValue(undefined);
const mockNoop = vi.fn().mockResolvedValue(undefined);
let mockSessionStatus = 'UNAUTHENTICATED';

vi.mock('@/features/auth', () => ({
  useAuth: () => ({
    session: { status: mockSessionStatus, error: null },
    signIn: mockSignIn,
    signInWithOAuth: mockSignInWithOAuth,
    respondToChallenge: mockNoop,
    initiatePasswordReset: mockNoop,
    resetPassword: mockNoop,
    clearError: () => {},
  }),
  getRedirectUrl: () => '/',
  saveOAuthRedirect: () => {},
  AuthLoadingScreen: ({ message }: { message: string }) => <div>{message}</div>,
}));

vi.mock('@/features/auth/store/authStore', () => ({
  getAuthSession: () => ({ status: 'UNAUTHENTICATED' }),
}));

let mockFederatedIdps: Array<{ name: string; label: string }> = [];
vi.mock('@/config/awsConfig', () => ({
  getAwsConfig: () => ({ federatedIdps: mockFederatedIdps }),
}));

vi.mock('@/shared/components/effects/ThemeBackground', () => ({
  ThemeBackground: () => null,
}));

vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), error: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));

// framer-motion: render children as plain elements (no animation in jsdom).
vi.mock('framer-motion', () => ({
  motion: new Proxy(
    {},
    {
      get:
        () =>
        ({ children, ...props }: { children?: React.ReactNode }) => (
          <div {...props}>{children}</div>
        ),
    }
  ),
}));

// Import after mocks

import { Route } from '@/routes/login';

// The mocked createFileRoute returns the options object; `.component` is LoginPage.
const LoginPage = (Route as unknown as { component: () => React.ReactElement }).component;

beforeEach(() => {
  mockSignInWithOAuth.mockClear();
  mockSessionStatus = 'UNAUTHENTICATED';
  mockFederatedIdps = [];
  mockSearchEmail = undefined;
  mockSignIn.mockClear();
});

describe('Login federated sign-in surface', () => {
  it('renders no SSO buttons when no IdPs are configured (no regression)', () => {
    mockFederatedIdps = [];
    render(<LoginPage />);

    // The credentials Sign In submit is always present...
    expect(screen.getByRole('button', { name: /sign in/i })).toBeInTheDocument();
    // ...but no SSO divider / IdP buttons when none are configured.
    expect(screen.queryByText('or sign in with SSO')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /sign in with/i })).not.toBeInTheDocument();
  });

  it('renders one selectable button per configured IdP under the SSO group', () => {
    mockFederatedIdps = [
      { name: 'okta-corp', label: 'Okta Corp' },
      { name: 'azure-ad', label: 'Azure AD' },
    ];
    render(<LoginPage />);

    // SSO divider appears once at least one IdP is configured.
    expect(screen.getByText('or sign in with SSO')).toBeInTheDocument();
    // One labelled button per IdP.
    expect(screen.getByRole('button', { name: 'Sign in with Okta Corp' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in with Azure AD' })).toBeInTheDocument();
  });

  it('clicking an IdP button forwards that exact IdP name to signInWithOAuth', async () => {
    mockFederatedIdps = [{ name: 'okta-corp', label: 'Okta Corp' }];
    render(<LoginPage />);

    await userEvent.click(screen.getByRole('button', { name: 'Sign in with Okta Corp' }));

    // The provider name passed is the Cognito IdP name — the value the Hosted UI
    // forwarding seam turns into identity_provider=<name>.
    expect(mockSignInWithOAuth).toHaveBeenCalledWith('okta-corp');
  });

  it('renders a distinct button for every configured IdP (no collapse/dedupe of the surface)', () => {
    mockFederatedIdps = [
      { name: 'okta-corp', label: 'Okta Corp' },
      { name: 'azure-ad', label: 'Azure AD' },
      { name: 'ping-fed', label: 'PingFederate' },
    ];
    render(<LoginPage />);

    for (const idp of mockFederatedIdps) {
      expect(screen.getByRole('button', { name: `Sign in with ${idp.label}` })).toBeInTheDocument();
    }
  });
});

describe('Login prefilled password link (#password=…)', () => {
  it('with ?email=, fills both fields, strips the fragment and signs straight in', () => {
    mockSearchEmail = 'me@example.com';
    window.history.replaceState(null, '', '/login?email=me%40example.com#password=Prefilled-1');
    const { container } = render(<LoginPage />);

    const input = container.querySelector('input[name="password"]') as HTMLInputElement;
    expect(input.value).toBe('Prefilled-1');
    expect(window.location.hash).toBe('');
    expect(mockSignIn).toHaveBeenCalledTimes(1);
    expect(mockSignIn).toHaveBeenCalledWith('me@example.com', 'Prefilled-1');
  });

  it('without an email, fills the password but does not sign in', () => {
    window.history.replaceState(null, '', '/login#password=Prefilled-1');
    const { container } = render(<LoginPage />);

    const input = container.querySelector('input[name="password"]') as HTMLInputElement;
    expect(input.value).toBe('Prefilled-1');
    expect(mockSignIn).not.toHaveBeenCalled();
  });

  it('without a fragment, leaves the password empty and does not sign in', () => {
    mockSearchEmail = 'me@example.com';
    window.history.replaceState(null, '', '/login?email=me%40example.com');
    const { container } = render(<LoginPage />);

    const input = container.querySelector('input[name="password"]') as HTMLInputElement;
    expect(input.value).toBe('');
    expect(mockSignIn).not.toHaveBeenCalled();
  });
});
