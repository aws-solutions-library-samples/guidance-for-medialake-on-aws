/**
 * ActivityView: the activity stream. Humanized rows (actor chip + action +
 * resource), four-level severity badges, the Authorization-decisions tab (a
 * fixed event-class filter), facet-driven dropdowns, the platform-scope toggle
 * (platform.activity holders only) and the export affordance (activity:export).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render as rtlRender, screen, cleanup, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { AbilityContext, createAbilityFor, UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('@/shared/api', async (orig) => {
  const real = await orig<typeof import('@/shared/api')>();
  return {
    ...real,
    api: {
      ...real.api,
      get: (...a: unknown[]) => apiGet(...a),
      post: (...a: unknown[]) => apiPost(...a),
    },
  };
});

import { ActivityView } from '../ActivityView';

const EVENTS = {
  items: [
    {
      eventId: 'evt-1',
      tenantId: 'tenant-a',
      source: 'media-lake.tenants',
      detailType: 'TenantUpdated',
      timestamp: '2026-12-01T10:20:30Z',
      actorId: 'user-123',
      actorType: 'user',
      actorLabel: 'Avery Example',
      actionType: 'tenant_updated',
      resourceType: 'tenant',
      resourceId: 'tenant-a',
      resourceLabel: 'Example News',
      severity: 'info',
      summary: 'Avery Example updated tenant Example News',
      detail: { nested: { value: 1 } },
    },
    {
      eventId: 'evt-2',
      tenantId: 'tenant-a',
      source: 'media-lake.auth',
      detailType: 'SecurityAnomaly',
      timestamp: '2026-12-01T09:00:00Z',
      actorId: null,
      actorType: null,
      actorLabel: null,
      actionType: null,
      resourceType: null,
      resourceId: null,
      resourceLabel: null,
      severity: 'critical',
      summary: null,
      detail: {},
    },
  ],
  pagination: { nextCursor: null, hasMore: false, pageSize: 25 },
};

const FACETS = {
  facets: {
    actionType: [{ value: 'tenant_updated', count: 3 }],
    resourceType: [{ value: 'tenant', count: 3 }],
    severity: [{ value: 'info', count: 2 }],
    source: [{ value: 'media-lake.tenants', count: 3 }],
    detailType: [{ value: 'TenantUpdated', count: 3 }],
    actorId: [{ value: 'user-123', count: 3, label: 'Avery Example', actorType: 'user' }],
  },
};

function makeUser(scopes: string[]): MediaLakeUser {
  return {
    userId: 'u',
    tenantId: 'tenant-a',
    email: 'e@example.com',
    scopes,
    teams: [],
    roles: [],
  } as MediaLakeUser;
}

function render(ui: ReactElement, scopes: string[]) {
  const user = makeUser(scopes);
  const ability = createAbilityFor(user);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return rtlRender(
    <QueryClientProvider client={qc}>
      <AbilityContext.Provider value={ability}>
        <UserContext.Provider value={user}>{ui}</UserContext.Provider>
      </AbilityContext.Provider>
    </QueryClientProvider>
  );
}

beforeEach(() => {
  apiGet.mockImplementation((url: string) =>
    Promise.resolve(url.startsWith('activity/facets') ? { data: FACETS } : { data: EVENTS })
  );
  apiPost.mockResolvedValue({ data: { jobId: 'job-1', status: 'pending' } });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('ActivityView', () => {
  it('renders humanized rows with actor label, action and severity badge', async () => {
    render(<ActivityView />, ['activity:list']);
    expect(await screen.findByText('Avery Example')).toBeInTheDocument();
    expect(screen.getByText('tenant updated')).toBeInTheDocument();
    expect(screen.getByText('tenant Example News')).toBeInTheDocument();
    // Scope severity labels to the table — the severity Select offers them too.
    const table = screen.getByRole('table');
    expect(within(table).getByText('Info')).toBeInTheDocument();
    // The un-annotated event falls back to its event name, severity still shown.
    expect(screen.getByText('SecurityAnomaly')).toBeInTheDocument();
    expect(within(table).getByText('Critical')).toBeInTheDocument();
  });

  it('shows the actor user id beside the name', async () => {
    render(<ActivityView />, ['activity:list']);
    expect(await screen.findByText('Avery Example')).toBeInTheDocument();
    // The id disambiguates two people with the same name; shown without its type prefix.
    expect(screen.getByTestId('activity-actor-id')).toHaveTextContent('user-123');
  });

  it('shows a labelless actor by its id once, not twice', async () => {
    const labelless = {
      ...EVENTS,
      items: [{ ...EVENTS.items[0], actorId: 'user:abc-1', actorLabel: null }],
    };
    apiGet.mockImplementation((url: string) =>
      Promise.resolve(url.startsWith('activity/facets') ? { data: FACETS } : { data: labelless })
    );
    render(<ActivityView />, ['activity:list']);
    expect(await screen.findByText('abc-1')).toBeInTheDocument();
    expect(screen.queryByTestId('activity-actor-id')).not.toBeInTheDocument();
  });

  it('expands a row to the raw event detail', async () => {
    const user = userEvent.setup();
    render(<ActivityView />, ['activity:list']);
    await screen.findByText('Avery Example');
    const [expand] = screen.getAllByRole('button', { name: 'Show event detail' });
    await user.click(expand);
    const detail = await screen.findByTestId('activity-detail');
    expect(within(detail).getByText(/nested/)).toBeInTheDocument();
  });

  it('queries the auth-decision stream when its tab is selected', async () => {
    const user = userEvent.setup();
    render(<ActivityView />, ['activity:list']);
    await screen.findByText('Avery Example');
    await user.click(screen.getByRole('tab', { name: 'Authorization decisions' }));
    const authCall = apiGet.mock.calls
      .map(([url]) => url as string)
      .find(
        (url) =>
          url.startsWith('activity?') &&
          url.includes('includeAuthDecisions=true') &&
          url.includes('eventType=AuthorizationDecision')
      );
    expect(authCall).toBeDefined();
  });

  it('hides the platform-scope toggle and export button without the grants', async () => {
    render(<ActivityView />, ['activity:list']);
    await screen.findByText('Avery Example');
    expect(screen.queryByText('Show activity across all tenants')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Export' })).not.toBeInTheDocument();
  });

  it('shows the platform-scope toggle for a platform.activity holder', async () => {
    render(<ActivityView />, ['activity:list', 'platform.activity:list']);
    await screen.findByText('Avery Example');
    expect(screen.getByText('Show activity across all tenants')).toBeInTheDocument();
  });

  it('defaultPlatformScope starts cross-tenant for a platform.activity holder', async () => {
    render(<ActivityView defaultPlatformScope />, ['activity:list', 'platform.activity:list']);
    await screen.findByText('Avery Example');
    const firstListCall = apiGet.mock.calls
      .map(([url]) => url as string)
      .find((url) => url.startsWith('activity?') || url === 'activity');
    expect(firstListCall).toContain('platformScope=true');
  });

  it('defaultPlatformScope is ignored without the platform grant', async () => {
    render(<ActivityView defaultPlatformScope />, ['activity:list']);
    await screen.findByText('Avery Example');
    const scoped = apiGet.mock.calls
      .map(([url]) => url as string)
      .filter((url) => url.includes('platformScope=true'));
    expect(scoped).toHaveLength(0);
  });

  it('starts an export with the strict detailType body key', async () => {
    const user = userEvent.setup();
    render(<ActivityView />, ['activity:list', 'activity:export']);
    await screen.findByText('Avery Example');
    await user.click(screen.getByRole('button', { name: 'Export' }));
    await user.click(await screen.findByRole('button', { name: 'Export', hidden: false }));
    // The dialog's primary action posts the job.
    const exportButtons = screen.getAllByRole('button', { name: 'Export' });
    await user.click(exportButtons[exportButtons.length - 1]);
    expect(apiPost).toHaveBeenCalledWith(
      'activity/export',
      expect.objectContaining({ format: 'csv' })
    );
    const body = apiPost.mock.calls[0][1] as Record<string, unknown>;
    expect('eventType' in body).toBe(false);
  });
});
