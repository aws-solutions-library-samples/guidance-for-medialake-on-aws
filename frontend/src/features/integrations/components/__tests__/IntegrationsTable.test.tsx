/**
 * IntegrationsTable — data-grid migration tests.
 *
 * IntegrationsTable keeps its existing public contract (`filters?` +
 * `onSelect?`) and fetches its rows internally via `useIntegrations`; the table
 * is now rendered by the shared data-grid. These tests mock that hook and the
 * REAL `{ filters?, onSelect? }` prop signature, pinning grid behavior: rows
 * render, badges/labels render, a row click navigates via `onSelect`, and the
 * loading / error / empty states are handled.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Mocks (data + i18n + formatter) — mirrors the established teams test setup.

const mockUseIntegrations = vi.fn();

vi.mock('../../api', () => ({
  useIntegrations: (...args: unknown[]) => mockUseIntegrations(...args),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/features/asset-detail/utils/metadata-formatters', () => ({
  formatDate: (d: string) => d,
}));

import { IntegrationsTable } from '../IntegrationsTable';
import type { Integration } from '../../types';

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
    name: 'twilio',
    displayName: 'Twilio',
    type: 'inference_provider',
    provider: 'twilio',
    authMethod: 'api_key',
    credentials: {},
    secretArn: 'arn:aws:secretsmanager:us-east-1:123:secret:test',
    secretVersion: 'v1',
    tags: [],
    status: 'active',
    health: { status: 'healthy' },
    owner: 'user-1',
    createdBy: 'user-1',
    version: 1,
    createdAt: '2026-06-01T00:00:00Z',
    updatedAt: '2026-06-01T00:00:00Z',
    ...overrides,
  } as Integration;
}

function renderTable(
  data: Integration[] | undefined = [],
  isLoading = false,
  error: Error | null = null,
  onSelect?: (integration: Integration) => void
) {
  mockUseIntegrations.mockReturnValue({ data, isLoading, error });
  return render(<IntegrationsTable onSelect={onSelect} />, { wrapper: createWrapper() });
}

// Tests

describe('IntegrationsTable (data-grid)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders integrations and navigates on row click', async () => {
    const onSelect = vi.fn();
    const user = userEvent.setup();
    const integration = makeMockIntegration();
    renderTable([integration], false, null, onSelect);

    expect(screen.getByText('Twilio')).toBeInTheDocument();
    await user.click(screen.getByText('Twilio'));
    expect(onSelect).toHaveBeenCalledWith(integration);
  });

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

  it('renders status, health, type, and auth method labels', () => {
    renderTable([makeMockIntegration()]);

    expect(screen.getByText('STATUS.ACTIVE')).toBeInTheDocument();
    expect(screen.getByText('common:HEALTH.BAND.HEALTHY')).toBeInTheDocument();
    expect(screen.getByText('TYPES.INFERENCE_PROVIDER')).toBeInTheDocument();
    expect(screen.getByText('AUTH_METHODS.API_KEY')).toBeInTheDocument();
  });

  it('renders the provider fallback when provider is missing', () => {
    renderTable([makeMockIntegration({ provider: undefined })]);
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('shows empty state when no integrations', () => {
    renderTable([]);
    expect(screen.getByText('EMPTY.TITLE')).toBeInTheDocument();
    expect(screen.getByText('EMPTY.DESC')).toBeInTheDocument();
  });

  it('shows error state on error', () => {
    renderTable([], false, new Error('fail'));
    expect(screen.getByText('ERRORS.LOAD_FAILED')).toBeInTheDocument();
  });

  it('does not show empty state while loading', () => {
    renderTable(undefined, true);
    expect(screen.queryByText('EMPTY.TITLE')).not.toBeInTheDocument();
  });

  it('renders multiple integrations', () => {
    renderTable([
      makeMockIntegration({ integrationId: 'int-001', displayName: 'OpenAI One' }),
      makeMockIntegration({
        integrationId: 'int-002',
        displayName: 'Bedrock One',
        provider: 'AWS',
        authMethod: 'aws_iam_role',
        health: { status: 'degraded' },
      }),
    ]);

    expect(screen.getByText('OpenAI One')).toBeInTheDocument();
    expect(screen.getByText('Bedrock One')).toBeInTheDocument();
  });

  it('expands a row to reveal the inline credentials panel', async () => {
    const user = userEvent.setup();
    renderTable([makeMockIntegration({ credentials: { api_key: 'sk-***masked***' } })]);

    expect(screen.queryByText('DETAIL.CREDENTIALS')).toBeNull();
    // aria-label echoes the i18n key under the mocked useI18n.
    await user.click(screen.getAllByRole('button', { name: 'EXPANSION.EXPAND_ROW' })[0]);

    expect(screen.getByText('DETAIL.CREDENTIALS')).toBeInTheDocument();
    expect(screen.getByText('api_key:')).toBeInTheDocument();
    expect(screen.getByText('sk-***masked***')).toBeInTheDocument();
  });

  it('shows the no-credentials fallback when a row has none', async () => {
    const user = userEvent.setup();
    renderTable([makeMockIntegration({ credentials: {} })]);

    await user.click(screen.getAllByRole('button', { name: 'EXPANSION.EXPAND_ROW' })[0]);
    expect(screen.getByText('DETAIL.NO_CREDENTIALS')).toBeInTheDocument();
  });
});
