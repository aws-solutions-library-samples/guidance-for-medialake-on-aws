/**
 * Integration lifecycle console — unit tests.
 *
 * Covers the console build-out:
 *
 * * **RotateCredentialsDialog** — the reason it exists: the detail view used to
 *   call rotate with an empty `credentials: {}` body, which the backend always
 *   rejects, so the button could never succeed. The dialog must collect the
 *   auth-method's required fields and refuse to submit until they are present.
 * * **matchesFilters** — free-text search over the fields a user would type.
 * * **RotationBadge** — surfaces `nextRotationAt`, which the reminder worker has
 *   always computed but nothing displayed.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger');

const mockRotate = vi.fn();
vi.mock('@/features/integrations/api', () => ({
  useRotateCredentials: () => ({ mutate: mockRotate, isPending: false }),
  useCreateIntegration: () => ({ mutate: vi.fn(), isPending: false }),
}));

import {
  RotateCredentialsDialog,
  prefillFromExisting,
} from '@/shared/components/integrations/RotateCredentialsDialog';
import { matchesFilters, EMPTY_FILTERS } from '../components/IntegrationFilterBar';
import { daysUntil, rotationVariant } from '../components/RotationBadge';
import type { Integration } from '../types';

function makeIntegration(overrides: Partial<Integration> = {}): Integration {
  return {
    integrationId: 'int-1',
    name: 'prod-key',
    displayName: 'Prod Key',
    type: 'pipeline_node',
    authMethod: 'api_key',
    credentials: { apiKey: '********abc' },
    secretArn: 'arn:aws:secretsmanager:::secret:x',
    secretVersion: 'v1',
    tags: ['prod'],
    status: 'active',
    health: { status: 'healthy' },
    owner: 'u-1',
    createdBy: 'u-1',
    version: 3,
    ...overrides,
  } as Integration;
}

function wrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

describe('RotateCredentialsDialog', () => {
  beforeEach(() => {
    mockRotate.mockClear();
  });

  it('does not rotate while a required field is empty', async () => {
    const user = userEvent.setup();
    render(<RotateCredentialsDialog isOpen onClose={vi.fn()} integration={makeIntegration()} />, {
      wrapper: wrapper(),
    });

    // The rotate button is disabled until apiKey is supplied, so an empty body
    // can never reach the API (which is what used to happen).
    const rotateButton = screen.getByRole('button', { name: 'ACTIONS.ROTATE' });
    expect(rotateButton).toBeDisabled();

    await user.click(rotateButton);
    expect(mockRotate).not.toHaveBeenCalled();
  });

  it('sends the entered credentials once the required field is filled', async () => {
    const user = userEvent.setup();
    render(<RotateCredentialsDialog isOpen onClose={vi.fn()} integration={makeIntegration()} />, {
      wrapper: wrapper(),
    });

    await user.type(screen.getByLabelText('FORM.API_KEY'), 'sk-new-value');
    await user.click(screen.getByRole('button', { name: 'ACTIONS.ROTATE' }));

    expect(mockRotate).toHaveBeenCalledTimes(1);
    expect(mockRotate.mock.calls[0][0]).toEqual({
      id: 'int-1',
      credentials: { apiKey: 'sk-new-value' },
    });
  });

  it('sends carried-over config together with the new secret', async () => {
    const user = userEvent.setup();
    render(
      <RotateCredentialsDialog
        isOpen
        onClose={vi.fn()}
        integration={makeIntegration({
          credentials: { apiKey: '********abc', headerName: 'X-Api-Key' },
        })}
      />,
      { wrapper: wrapper() }
    );

    await user.type(screen.getByLabelText('FORM.API_KEY'), 'sk-rotated');
    await user.click(screen.getByRole('button', { name: 'ACTIONS.ROTATE' }));

    expect(mockRotate.mock.calls[0][0].credentials).toEqual({
      headerName: 'X-Api-Key',
      apiKey: 'sk-rotated',
    });
  });

  it('requires BOTH basic-auth fields', async () => {
    const user = userEvent.setup();
    render(
      <RotateCredentialsDialog
        isOpen
        onClose={vi.fn()}
        integration={makeIntegration({ authMethod: 'basic_auth', credentials: {} })}
      />,
      { wrapper: wrapper() }
    );

    await user.type(screen.getByLabelText('FORM.USERNAME'), 'svc-user');
    // Password still missing — must stay blocked.
    expect(screen.getByRole('button', { name: 'ACTIONS.ROTATE' })).toBeDisabled();

    await user.type(screen.getByLabelText('FORM.PASSWORD'), 'pw');
    expect(screen.getByRole('button', { name: 'ACTIONS.ROTATE' })).toBeEnabled();
  });

  it('renders the single opaque field for a secure_value integration', () => {
    render(
      <RotateCredentialsDialog
        isOpen
        onClose={vi.fn()}
        integration={makeIntegration({
          type: 'secure_value',
          authMethod: 'opaque',
          credentials: {},
        })}
      />,
      { wrapper: wrapper() }
    );

    expect(screen.getByLabelText('FORM.SECURE_VALUE')).toBeInTheDocument();
    expect(screen.queryByLabelText('FORM.API_KEY')).not.toBeInTheDocument();
  });

  it('warns that the replacement takes effect before caches expire', () => {
    render(<RotateCredentialsDialog isOpen onClose={vi.fn()} integration={makeIntegration()} />, {
      wrapper: wrapper(),
    });
    expect(screen.getByText('DIALOGS.ROTATE_WARNING')).toBeInTheDocument();
  });
});

describe('prefillFromExisting', () => {
  // Rotation replaces the WHOLE credential document, so readable config that the
  // operator does not retype would be lost — a valid-looking credential that no
  // longer works.
  it('carries over readable configuration', () => {
    expect(
      prefillFromExisting({
        apiKey: '********abc',
        headerName: 'X-Api-Key',
        headerPrefix: 'Bearer',
      })
    ).toEqual({ headerName: 'X-Api-Key', headerPrefix: 'Bearer' });
  });

  it('never carries over a masked secret as if it were real', () => {
    expect(prefillFromExisting({ apiKey: '********abc' })).toEqual({});
    expect(prefillFromExisting({ password: '********' })).toEqual({});
  });

  it('carries over an OAuth token URL but not the client secret', () => {
    expect(
      prefillFromExisting({
        clientId: 'client-123',
        clientSecret: '********xyz',
        tokenUrl: 'https://idp.example.com/token',
      })
    ).toEqual({ clientId: 'client-123', tokenUrl: 'https://idp.example.com/token' });
  });

  it('drops empty values and tolerates a missing credentials object', () => {
    expect(prefillFromExisting({ headerName: '' })).toEqual({});
    expect(prefillFromExisting(undefined as unknown as Record<string, string>)).toEqual({});
  });
});

describe('matchesFilters', () => {
  const row = {
    name: 'prod-fireworks',
    displayName: 'Fireworks Production',
    provider: 'fireworks',
    tags: ['inference', 'prod'],
  };

  it('matches everything when the query is empty', () => {
    expect(matchesFilters(row, EMPTY_FILTERS)).toBe(true);
  });

  it.each([
    ['name', 'prod-fire'],
    ['display name', 'Production'],
    ['provider', 'fireworks'],
    ['tag', 'inference'],
  ])('matches on %s', (_label, search) => {
    expect(matchesFilters(row, { ...EMPTY_FILTERS, search })).toBe(true);
  });

  it('is case-insensitive', () => {
    expect(matchesFilters(row, { ...EMPTY_FILTERS, search: 'FIREWORKS' })).toBe(true);
  });

  it('excludes non-matching rows', () => {
    expect(matchesFilters(row, { ...EMPTY_FILTERS, search: 'coactive' })).toBe(false);
  });

  it('tolerates a row with no provider or tags', () => {
    expect(matchesFilters({ name: 'bare' }, { ...EMPTY_FILTERS, search: 'bare' })).toBe(true);
  });
});

describe('RotationBadge helpers', () => {
  const now = new Date('2026-08-16T00:00:00Z');

  it('counts whole days until rotation', () => {
    expect(daysUntil('2026-08-26T00:00:00Z', now)).toBe(10);
  });

  it('returns a non-positive count once overdue', () => {
    expect(daysUntil('2026-08-15T00:00:00Z', now)).toBeLessThanOrEqual(0);
  });

  it('returns NaN for an unparseable date rather than a bogus count', () => {
    expect(Number.isNaN(daysUntil('not-a-date', now))).toBe(true);
  });

  it.each([
    [-1, 'danger'],
    [0, 'danger'],
    [3, 'danger'],
    [7, 'warning'],
    [14, 'warning'],
    [30, 'default'],
  ])('maps %s days to the %s variant', (days, expected) => {
    expect(rotationVariant(days as number)).toBe(expected);
  });
});
