/**
 * IntegrationsPage — Unit Tests
 *
 * Tests that IntegrationsPage renders page title, tabs, create button,
 * and that IntegrationsTable renders columns, data, badges, and masked credentials.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { Integration } from '../types';
import { IntegrationsTable } from '../components/IntegrationsTable';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger');

vi.mock('@/features/asset-detail/utils/metadata-formatters', () => ({
  formatDate: (d: string) => d,
}));

// Mock lucide-react icons to simple spans. Spread the real module so icons used
// by the shared data-grid (ChevronsUpDown, etc.) remain defined.
vi.mock('lucide-react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('lucide-react')>();
  return {
    ...actual,
    Plus: (props: Record<string, unknown>) => <span data-testid="icon-plus" {...props} />,
    Plug: (props: Record<string, unknown>) => <span data-testid="icon-plug" {...props} />,
    RotateCw: (props: Record<string, unknown>) => <span data-testid="icon-rotate" {...props} />,
  };
});

// API hook mocks
const mockUseIntegrations = vi.fn();
const mockUseTestConnection = vi.fn();
const mockUseRotateCredentials = vi.fn();
const mockUseCreateIntegration = vi.fn();
const mockUseStartSignIn = vi.fn(() => ({ mutate: vi.fn(), isPending: false }));

vi.mock('../api', () => ({
  useIntegrations: (...args: unknown[]) => mockUseIntegrations(...args),
  useIntegration: vi.fn(),
  useCreateIntegration: () => mockUseCreateIntegration(),
  useUpdateIntegration: vi.fn(),
  useDeleteIntegration: vi.fn(),
  useTestConnection: () => mockUseTestConnection(),
  useStartOAuthSignIn: () => mockUseStartSignIn(),
  useRotateCredentials: () => mockUseRotateCredentials(),
  useIntegrationAudit: vi.fn(),
  integrationKeys: {
    all: ['integrations'],
    lists: () => ['integrations', 'list'],
    list: (f: unknown) => ['integrations', 'list', f],
    details: () => ['integrations', 'detail'],
    detail: (id: string) => ['integrations', 'detail', id],
    custom: (k: string) => ['integrations', k],
  },
}));

// Mock CreateIntegrationDialog to avoid deep dependency tree
vi.mock('@/shared/components/integrations', () => ({
  CreateIntegrationDialog: ({ isOpen }: { isOpen: boolean }) =>
    isOpen ? <div data-testid="create-dialog">CreateIntegrationDialog</div> : null,
  RotateCredentialsDialog: () => null,
  EditIntegrationDialog: () => null,
}));

const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
vi.mock('@/shared/toast', () => ({ toast: mockToast }));

// Mock FeatureErrorBoundary to just render children
vi.mock('@/shared/components/errors', () => ({
  FeatureErrorBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

function makeMockIntegration(overrides: Partial<Integration> = {}): Integration {
  return {
    integrationId: 'int-001',
    tenantId: 'tenant-1',
    name: 'my-openai',
    displayName: 'My OpenAI',
    type: 'inference_provider',
    provider: 'OpenAI',
    authMethod: 'api_key',
    credentials: { apiKey: '*****key' },
    secretArn: 'arn:aws:secretsmanager:us-east-1:123:secret:test',
    secretVersion: 'v1',
    tags: ['ai'],
    status: 'active',
    health: { status: 'healthy' },
    owner: 'user-1',
    createdBy: 'user-1',
    version: 1,
    createdAt: '2025-01-01T00:00:00Z',
    updatedAt: '2025-01-15T00:00:00Z',
    ...overrides,
  };
}

// Tests — IntegrationsPage

describe('IntegrationsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseIntegrations.mockReturnValue({ data: [], isLoading: false, error: null });
    mockUseTestConnection.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseRotateCredentials.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseCreateIntegration.mockReturnValue({ mutate: vi.fn(), isPending: false });
  });

  // Lazy import so mocks are applied first
  async function renderPage() {
    const { IntegrationsPage } = await import('../components/IntegrationsPage');
    return render(<IntegrationsPage />, { wrapper: createWrapper() });
  }

  it('renders page title and description', async () => {
    await renderPage();
    expect(screen.getByText('TITLE')).toBeInTheDocument();
    expect(screen.getByText('DESC')).toBeInTheDocument();
  });

  it('renders Create Integration button', async () => {
    await renderPage();
    expect(screen.getByText('ACTIONS.CREATE')).toBeInTheDocument();
  });

  it('renders the type/status/search filter bar', async () => {
    await renderPage();
    // The two-tab layout (All / Inference providers) was replaced by a filter bar,
    // because five of the seven types and all eight statuses were unreachable in
    // the tabbed UI.
    expect(screen.getByLabelText('FILTERS.SEARCH')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.TYPE')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.STATUS')).toBeInTheDocument();
  });

  it('opens CreateIntegrationDialog when Create button is clicked', async () => {
    const user = userEvent.setup();
    await renderPage();

    expect(screen.queryByTestId('create-dialog')).not.toBeInTheDocument();

    const createBtn = screen.getByText('ACTIONS.CREATE');
    await user.click(createBtn);

    expect(screen.getByTestId('create-dialog')).toBeInTheDocument();
  });
});

// Tests — the connection test result in the detail view

describe('IntegrationsPage connection test', () => {
  const mutate = vi.fn();

  beforeEach(async () => {
    vi.clearAllMocks();
    const api = await import('../api');
    (api.useIntegration as unknown as ReturnType<typeof vi.fn>).mockReturnValue({
      data: undefined,
    });
    (api.useDeleteIntegration as unknown as ReturnType<typeof vi.fn>).mockReturnValue({
      mutate: vi.fn(),
      isPending: false,
    });
    mockUseTestConnection.mockReturnValue({ mutate, isPending: false });
    mockUseRotateCredentials.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseCreateIntegration.mockReturnValue({ mutate: vi.fn(), isPending: false });
  });

  async function openDetailAndTest(result: Record<string, unknown>) {
    const tams = makeMockIntegration({
      integrationId: 'int-tams',
      displayName: 'Studio store',
      type: 'storage_connector',
      provider: 'tams',
    });
    mockUseIntegrations.mockReturnValue({ data: [tams], isLoading: false, error: null });
    mutate.mockImplementation((_vars, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess(result)
    );
    const user = userEvent.setup();
    const { IntegrationsPage } = await import('../components/IntegrationsPage');
    render(<IntegrationsPage />, { wrapper: createWrapper() });
    await user.click(screen.getByText('Studio store'));
    await user.click(screen.getByText('ACTIONS.TEST_CONNECTION'));
  }

  it('shows each check, the facts and the verdict after a passing TAMS probe', async () => {
    await openDetailAndTest({
      status: 'success',
      latencyMs: 812,
      message: 'The token endpoint granted a token and the store answered GET /service',
      testedAt: '2026-11-08T00:00:00Z',
      probe: 'tams',
      reason: 'OK',
      checks: [
        { name: 'credential_complete', status: 'passed' },
        { name: 'configured_scopes', status: 'skipped' },
        { name: 'service_reachable', status: 'passed' },
      ],
      facts: {
        endpointHost: 'store.example.test',
        tokenHost: 'auth.example.test',
        grantedScopes: ['tams-api/read', 'tams-api/write', 'tams-api/delete'],
        serviceApiVersion: '7.0',
      },
    });

    expect(mutate).toHaveBeenCalledWith({ id: 'int-tams' }, expect.anything());
    expect(screen.getByText('CONNECTION_TEST.TITLE')).toBeInTheDocument();
    expect(screen.getByText('CONNECTION_TEST.PASSED')).toBeInTheDocument();
    expect(screen.getByText('CONNECTION_TEST.CHECKS.CREDENTIAL_COMPLETE')).toBeInTheDocument();
    expect(screen.getByText('CONNECTION_TEST.STATUS.SKIPPED')).toBeInTheDocument();
    expect(screen.getByText('store.example.test')).toBeInTheDocument();
    expect(screen.getByText('tams-api/delete')).toBeInTheDocument();
    expect(screen.getByText('7.0')).toBeInTheDocument();
    expect(mockToast.success).toHaveBeenCalledWith('TOAST.TEST_SUCCESS');
  });

  it('shows the failed check and the reason after a failing default probe', async () => {
    await openDetailAndTest({
      status: 'failure',
      latencyMs: 12,
      message:
        "This integration's provider has no connection probe, so the expectation cannot be checked",
      testedAt: '2026-11-08T00:00:00Z',
      probe: 'default',
      reason: 'EXPECTATION_UNSUPPORTED',
      checks: [{ name: 'credential_readable', status: 'passed' }],
      facts: {},
    });

    expect(screen.getByText('CONNECTION_TEST.FAILED')).toBeInTheDocument();
    expect(screen.getByTestId('connection-test-reason')).toHaveTextContent(
      'CONNECTION_TEST.REASONS.EXPECTATION_UNSUPPORTED'
    );
    expect(mockToast.error).toHaveBeenCalledWith('CONNECTION_TEST.REASONS.EXPECTATION_UNSUPPORTED');
  });
});

// Tests — IntegrationsTable

describe('IntegrationsTable', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseCreateIntegration.mockReturnValue({ mutate: vi.fn(), isPending: false });
  });

  function renderTable(
    data: Integration[] | undefined = [],
    isLoading = false,
    error: Error | null = null
  ) {
    mockUseIntegrations.mockReturnValue({ data, isLoading, error });
    return render(<IntegrationsTable />, { wrapper: createWrapper() });
  }

  it('renders correct column headers', () => {
    renderTable([makeMockIntegration()]);

    expect(screen.getByText('COLUMNS.NAME')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.TYPE')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.PROVIDER')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.AUTH_METHOD')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.STATUS')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.HEALTH')).toBeInTheDocument();
    expect(screen.getByText('COLUMNS.LAST_UPDATED')).toBeInTheDocument();
  });

  it('renders integration data with display name', () => {
    renderTable([makeMockIntegration()]);

    expect(screen.getByText('My OpenAI')).toBeInTheDocument();
    expect(screen.getByText('OpenAI')).toBeInTheDocument();
  });

  it('renders status and health badges', () => {
    renderTable([makeMockIntegration()]);

    expect(screen.getByText('STATUS.ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('common:HEALTH.BAND.HEALTHY')).toBeInTheDocument();
  });

  it('renders type and auth method labels', () => {
    renderTable([makeMockIntegration()]);

    expect(screen.getByText('TYPES.INFERENCE_PROVIDER')).toBeInTheDocument();
    expect(screen.getByText('AUTH_METHODS.API_KEY')).toBeInTheDocument();
  });

  it('shows empty state when no integrations', () => {
    renderTable([]);

    expect(screen.getByText('EMPTY.TITLE')).toBeInTheDocument();
    expect(screen.getByText('EMPTY.DESC')).toBeInTheDocument();
  });

  it('shows loading spinner when loading', () => {
    renderTable(undefined, true);

    // Should not show empty state while loading
    expect(screen.queryByText('EMPTY.TITLE')).not.toBeInTheDocument();
  });

  it('shows error state on error', () => {
    renderTable([], false, new Error('fail'));

    expect(screen.getByText('ERRORS.LOAD_FAILED')).toBeInTheDocument();
  });

  it('navigates on row click', async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    const integration = makeMockIntegration();
    mockUseIntegrations.mockReturnValue({ data: [integration], isLoading: false, error: null });
    render(<IntegrationsTable onSelect={onSelect} />, { wrapper: createWrapper() });

    await user.click(screen.getByText('My OpenAI'));
    expect(onSelect).toHaveBeenCalledWith(integration);
  });

  it('renders multiple integrations', () => {
    const integrations = [
      makeMockIntegration({
        integrationId: 'int-001',
        name: 'openai-1',
        displayName: 'OpenAI One',
      }),
      makeMockIntegration({
        integrationId: 'int-002',
        name: 'bedrock-1',
        displayName: 'Bedrock One',
        type: 'inference_provider',
        provider: 'AWS',
        authMethod: 'aws_iam_role',
        status: 'active',
        health: { status: 'degraded' },
      }),
    ];
    renderTable(integrations);

    expect(screen.getByText('OpenAI One')).toBeInTheDocument();
    expect(screen.getByText('Bedrock One')).toBeInTheDocument();
  });
});

// Tests — signing in to an OAuth integration

describe('IntegrationsPage OAuth sign-in', () => {
  const start = vi.fn();

  beforeEach(async () => {
    vi.clearAllMocks();
    const api = await import('../api');
    (api.useIntegration as unknown as ReturnType<typeof vi.fn>).mockReturnValue({
      data: undefined,
    });
    (api.useDeleteIntegration as unknown as ReturnType<typeof vi.fn>).mockReturnValue({
      mutate: vi.fn(),
      isPending: false,
    });
    mockUseTestConnection.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseRotateCredentials.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseCreateIntegration.mockReturnValue({ mutate: vi.fn(), isPending: false });
    mockUseStartSignIn.mockReturnValue({ mutate: start, isPending: false });
  });

  async function openBox(overrides: Partial<Integration>) {
    const box = makeMockIntegration({
      integrationId: 'int-box',
      displayName: 'Studio Box',
      type: 'storage_connector',
      provider: 'box',
      authMethod: 'oauth2_authorization_code',
      ...overrides,
    });
    mockUseIntegrations.mockReturnValue({ data: [box], isLoading: false, error: null });
    const user = userEvent.setup();
    const { IntegrationsPage } = await import('../components/IntegrationsPage');
    render(<IntegrationsPage />, { wrapper: createWrapper() });
    await user.click(screen.getByText('Studio Box'));
    return user;
  }

  it('offers Connect before anyone has signed in, and starts the sign-in', async () => {
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, assign });
    start.mockImplementation((_vars, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ authorizeUrl: 'https://account.example.com/authorize?state=x' })
    );
    const user = await openBox({});
    await user.click(screen.getByText('ACTIONS.CONNECT'));
    expect(start).toHaveBeenCalledWith({ id: 'int-box' }, expect.anything());
    expect(assign).toHaveBeenCalledWith('https://account.example.com/authorize?state=x');
    vi.unstubAllGlobals();
  });

  it('offers Reconnect when authorization is lost', async () => {
    await openBox({
      oauthState: { tokenExpiresAt: '2026-12-09T12:00:00Z', authorizationStatus: 'lost' },
    });
    expect(screen.getByText('ACTIONS.RECONNECT')).toBeInTheDocument();
    expect(screen.getByText('DETAIL.AUTHORIZATION_LOST')).toBeInTheDocument();
  });

  it('shows who is connected, and still lets them sign in again', async () => {
    // Signing in again is how an integration gets the provider's current scopes.
    start.mockImplementation(() => undefined);
    const user = await openBox({
      oauthState: {
        tokenExpiresAt: '2026-12-09T12:00:00Z',
        authorizationStatus: 'authorized',
        account: { id: '1', login: 'user@example.com' },
      },
    });
    expect(screen.queryByText('ACTIONS.CONNECT')).not.toBeInTheDocument();
    expect(screen.getByText('DETAIL.CONNECTED_AS')).toBeInTheDocument();
    await user.click(screen.getByText('ACTIONS.RECONNECT'));
    expect(start).toHaveBeenCalledWith({ id: 'int-box' }, expect.anything());
  });

  it('refuses to navigate to a non-https authorize address', async () => {
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, assign });
    start.mockImplementation((_vars, options: { onSuccess: (r: unknown) => void }) =>
      options.onSuccess({ authorizeUrl: 'http://account.example.com/authorize' })
    );
    const user = await openBox({});
    await user.click(screen.getByText('ACTIONS.CONNECT'));
    expect(assign).not.toHaveBeenCalled();
    expect(mockToast.error).toHaveBeenCalledWith('ERRORS.CONNECT_FAILED');
    vi.unstubAllGlobals();
  });

  it('shows no sign-in controls for other auth methods', async () => {
    await openBox({ authMethod: 'api_key', provider: 'tams' });
    expect(screen.queryByText('ACTIONS.CONNECT')).not.toBeInTheDocument();
  });

  it('opens the integration a link names (?integration=<id>), with Reconnect', async () => {
    const api = await import('../api');
    const box = makeMockIntegration({
      integrationId: 'int-box',
      displayName: 'Studio Box',
      provider: 'box',
      authMethod: 'oauth2_authorization_code',
      oauthState: { tokenExpiresAt: '2026-12-09T12:00:00Z', authorizationStatus: 'lost' },
    });
    const useIntegrationMock = api.useIntegration as unknown as ReturnType<typeof vi.fn>;
    useIntegrationMock.mockImplementation((id: string | null) => ({
      data: id === 'int-box' ? box : undefined,
    }));
    mockUseIntegrations.mockReturnValue({ data: [box], isLoading: false, error: null });
    const onIntegrationChange = vi.fn();
    const user = userEvent.setup();
    const { IntegrationsPage } = await import('../components/IntegrationsPage');
    render(<IntegrationsPage integrationId="int-box" onIntegrationChange={onIntegrationChange} />, {
      wrapper: createWrapper(),
    });

    expect(screen.getByText('ACTIONS.RECONNECT')).toBeInTheDocument();

    // Back goes to the list and clears the address.
    await user.click(screen.getByRole('button', { name: 'common:ACTIONS.BACK' }));
    expect(screen.queryByText('ACTIONS.RECONNECT')).not.toBeInTheDocument();
    expect(onIntegrationChange).toHaveBeenCalledWith(null);
  });
});
