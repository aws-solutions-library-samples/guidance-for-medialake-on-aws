/**
 * StorageConnectorCard Tests
 *
 * Tests for the connector card with tabbed interface, prominent QUEUE/DLQ numbers,
 * settings labelled by the type's declaration, and actions offered by capability.
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render as rtlRender, cleanup, screen } from '@testing-library/react';
import type { ReactElement } from 'react';
import userEvent from '@testing-library/user-event';
import { AbilityContext, createAbilityFor } from '@/authorization';
import type { Connector } from '../types';
import {
  FEED_ENDPOINT,
  FEED_ENTRY,
  feedConnector,
  listRow,
  S3_ENTRY,
  s3Connector,
  TAMS_ENTRY,
  tamsConnector,
} from './catalogFixtures';

/** Scopes matching an operator who may do everything the card offers. */
const ALL_CARD_SCOPES = [
  'connectors:list',
  'connectors:read',
  'connectors:update',
  'connectors:sync',
  'connectors:delete',
];

/** Render inside a real CASL ability so the card's PermissionGates resolve.
 * Default grants every card action (the pre-gating behavior); pass narrower
 * scopes to exercise the affordance mirror. */
function render(ui: ReactElement, scopes: string[] = ALL_CARD_SCOPES) {
  const ability = createAbilityFor({
    userId: 'u-test',
    tenantId: 't-test',
    email: 'test@example.com',
    scopes,
    teams: [],
    roles: [],
  });
  return rtlRender(<AbilityContext.Provider value={ability}>{ui}</AbilityContext.Provider>);
}

// Mock dependencies
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => {
      const map: Record<string, string> = {
        'CONNECTORS.CARD.QUEUE': 'Queue',
        'CONNECTORS.CARD.DLQ': 'DLQ',
        'CONNECTORS.CARD.OVERVIEW_TAB': 'Overview',
        'CONNECTORS.CARD.DETAILS_TAB': 'Details',
        'CONNECTORS.CARD.SETTINGS_TAB': 'Settings',
        'CONNECTORS.CARD.ACTIVITY_TAB': 'Activity',
        'CONNECTORS.UPGRADE': 'Upgrade',
        'CONNECTORS.SYNC': 'Sync',
        'CONNECTORS.PAUSE': 'Pause',
        'CONNECTORS.RESUME': 'Resume',
        'CONNECTORS.UPLOADS_ON': 'Uploads On',
        'CONNECTORS.UPLOADS_OFF': 'Uploads Off',
        'CONNECTORS.STATUS_ACTIVE': 'Active',
        'CONNECTORS.STATUS_SYNCING': 'Syncing',
        'CONNECTORS.STATUS_ERROR': 'Error',
        'CONNECTORS.STATUS_INACTIVE': 'Paused',
        'CONNECTORS.CARD.VIEW_DETAILS': 'Details',
        'CONNECTORS.VERSION_LABEL': 'Version:',
        'CONNECTORS.LAST_UPDATED': 'Last Updated',
        'CONNECTORS.CREATED_AT': 'Created',
        'CONNECTORS.DETAIL.WORKER_ROLE': 'Worker Role',
        'CONNECTORS.SETTINGS.NOT_SET': 'Not set',
        'common:ACTIONS.EDIT': 'Edit',
        'common:ACTIONS.DELETE': 'Delete',
        'common:ACTIONS.CANCEL': 'Cancel',
        'CONNECTORS.SYNC_CONFIRM.TITLE': 'Sync connector?',
        'CONNECTORS.SYNC_CONFIRM.CONFIRM': 'Start sync',
        'CONNECTORS.SYNC_CONFIRM.IN_PROGRESS': 'Syncing…',
      };
      return map[key] ?? key;
    },
  }),
}));

// The cards label settings by their type's newest declaration in the catalog.
vi.mock('../api', () => ({
  useConnectorTypeEntry: (type: string) =>
    ({ s3: S3_ENTRY, feed: FEED_ENTRY, tams: TAMS_ENTRY })[type as 's3' | 'feed' | 'tams'],
}));

// A connector that watches sources summarises them; the sources API is mocked here.
const { sourcesRead, failingSources } = vi.hoisted(() => ({
  sourcesRead: vi.fn<
    (id: string, options?: { poll?: boolean }) => { data: Array<Record<string, unknown>> }
  >(() => ({
    data: [
      { sourceRef: 'a', liveness: 'live' },
      { sourceRef: 'b', liveness: 'live' },
      { sourceRef: 'c', liveness: 'complete' },
    ],
  })),
  failingSources: () => ({
    data: [
      { sourceRef: 'a', liveness: 'live' },
      { sourceRef: 'b', liveness: 'live', error: { code: 'STORE_UNAVAILABLE', message: 'm' } },
    ],
  }),
}));
vi.mock('../api/sources', () => ({
  useConnectorSources: (id: string, options?: { poll?: boolean }) => sourcesRead(id, options),
}));

const { mockNavigate } = vi.hoisted(() => ({ mockNavigate: vi.fn() }));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock('framer-motion', () => ({
  motion: {
    div: ({ children, ...props }: Record<string, unknown>) => {
      // eslint-disable-next-line @typescript-eslint/no-unused-vars
      const { variants: _v, initial: _i, animate: _a, ...rest } = props;
      return <div {...rest}>{children as React.ReactNode}</div>;
    },
  },
}));

// Import after mocks
import { StorageConnectorCard } from '../components/StorageConnectorCard';

/** An S3 connector as the list serves it. */
const makeConnector = (overrides?: Partial<Connector>): Connector => ({
  ...listRow(s3Connector()),
  connectorId: 'conn-001',
  connectorRoleArn: undefined,
  ...overrides,
});

/** A connector of a type that is not S3 (see FEED_ENTRY), as the list serves it. */
const makeFeed = (overrides?: Partial<Connector>): Connector => ({
  ...listRow(feedConnector()),
  ...overrides,
});

const handlers = {
  onSync: vi.fn(),
  onEdit: vi.fn(),
  onDelete: vi.fn(),
  onUpgrade: vi.fn(),
};

/** The text of one settings row (label and value), by setting path. */
const row = (path: string) =>
  document.querySelector(`[data-setting="${path}"]`)?.textContent ?? null;

describe('StorageConnectorCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it('renders connector name and description', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByText('Production Media')).toBeTruthy();
    expect(screen.getByText('Main production media bucket')).toBeTruthy();
  });

  it('bounds long names and stacks the header on mobile without changing name navigation', async () => {
    const user = userEvent.setup();
    const name = 'Example News continuous live source with a long connector name';
    render(<StorageConnectorCard connector={makeConnector({ name })} {...handlers} />);

    const nameButton = screen.getByRole('button', { name });
    expect(nameButton).toHaveClass('w-full', 'truncate');
    expect(nameButton.parentElement).toHaveClass('min-w-0', 'w-full', 'sm:w-auto');
    expect(nameButton.parentElement?.parentElement).toHaveClass('flex-col', 'sm:flex-row');
    expect(screen.getByTestId('storage-connector-card')).toHaveClass('min-w-0');
    expect(screen.getByText('Active').parentElement).toHaveClass('shrink-0');

    await user.click(nameButton);
    expect(mockNavigate).toHaveBeenCalledWith(
      expect.objectContaining({ params: { connectorId: 'conn-001' } })
    );
  });

  it('keeps all card tabs in a bounded scroll row with keyboard navigation', async () => {
    const user = userEvent.setup();
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByRole('tablist')).toHaveClass('max-w-full', 'overflow-x-auto');
    for (const tab of screen.getAllByRole('tab')) {
      expect(tab).toHaveClass('shrink-0', 'whitespace-nowrap');
    }

    await user.click(screen.getByRole('tab', { name: 'Overview' }));
    await user.keyboard('{End}{Enter}');
    expect(screen.getByRole('tab', { name: 'Activity' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText(/^Created/)).toBeInTheDocument();
    expect(screen.queryByText('No recent activity')).not.toBeInTheDocument();
  });

  it('renders the type chip', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByText('S3')).toBeTruthy();
  });

  it('renders upload permission chip as Uploads On for read_write', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByText('Uploads On')).toBeTruthy();
  });

  it('renders upload permission chip as Uploads Off for read_only', () => {
    const connector = makeConnector();
    render(
      <StorageConnectorCard
        connector={{ ...connector, config: { ...connector.config, uploadPermission: 'read_only' } }}
        {...handlers}
      />
    );

    expect(screen.getByText('Uploads Off')).toBeTruthy();
  });

  it('renders live QUEUE and DLQ numbers from queueStats in overview tab', () => {
    render(
      <StorageConnectorCard
        connector={makeConnector({
          objectCount: 12450, // total ingested — must NOT drive the QUEUE tile
          queueStats: {
            queueDepth: 1234,
            sqsDlqDepth: 2,
            lambdaDlqDepth: 1,
            humanReviewPending: 3,
            sampledAt: '2026-07-20T00:00:00Z',
          },
        })}
        {...handlers}
      />
    );

    expect(screen.getByText('1,234')).toBeTruthy(); // live queue depth
    expect(screen.getByText('6')).toBeTruthy(); // 2 + 1 + 3 DLQ components
    expect(screen.getByText('Queue')).toBeTruthy();
    expect(screen.getByText('DLQ')).toBeTruthy();
  });

  it('falls back to bufferedEventCount for QUEUE before the first sample', () => {
    render(
      <StorageConnectorCard
        connector={makeConnector({ objectCount: 12450, bufferedEventCount: 42 })}
        {...handlers}
      />
    );

    expect(screen.getByText('42')).toBeTruthy();
  });

  it('shows 0 QUEUE / 0 DLQ when no live data exists (never a stub)', () => {
    render(
      <StorageConnectorCard connector={makeConnector({ objectCount: 12450 })} {...handlers} />
    );

    // Two zeros: one per tile.
    expect(screen.getAllByText('0')).toHaveLength(2);
  });

  it('renders action buttons: Upgrade, Sync, Details, Delete + header Edit pencil', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} canUpgrade />);

    expect(screen.getByRole('button', { name: 'Upgrade' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sync' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Details' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Delete' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Edit' })).toBeTruthy();
  });

  it('offers Upgrade only when a newer version is available', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);
    expect(screen.queryByRole('button', { name: 'Upgrade' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Sync' })).toBeTruthy();
  });

  it('truncates a long name inside the header and keeps the full name as its title', () => {
    const name = 'roots-connector-with-a-very-long-name';
    render(<StorageConnectorCard connector={makeConnector({ name })} {...handlers} />);
    const nameButton = screen.getByRole('button', { name });
    expect(nameButton.getAttribute('title')).toBe(name);
    expect(nameButton.className).toContain('truncate');
    expect(nameButton.className).toContain('w-full');
  });

  it('asks for confirmation before syncing and syncs once confirmed', async () => {
    const user = userEvent.setup();
    render(
      <StorageConnectorCard
        connector={makeConnector({ config: { ...makeConnector().config, prefix: 'media/' } })}
        {...handlers}
      />
    );

    await user.click(screen.getByRole('button', { name: 'Sync' }));
    expect(handlers.onSync).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog', { name: 'Sync connector?' })).toBeTruthy();
    expect(screen.getByTestId('sync-confirm-scope').textContent).toBe(
      's3://prod-media-bucket/media/'
    );

    await user.click(screen.getByRole('button', { name: 'Start sync' }));
    expect(handlers.onSync).toHaveBeenCalledTimes(1);
    expect(handlers.onSync).toHaveBeenCalledWith('conn-001');
  });

  it('makes no sync request when the confirmation is cancelled', async () => {
    const user = userEvent.setup();
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    await user.click(screen.getByRole('button', { name: 'Sync' }));
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(handlers.onSync).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('disables Sync while a sync is running', () => {
    render(<StorageConnectorCard connector={makeConnector({ status: 'syncing' })} {...handlers} />);

    const button = screen.getByRole('button', { name: 'Syncing…' });
    expect(button.hasAttribute('disabled') || button.getAttribute('aria-disabled') === 'true').toBe(
      true
    );
  });

  it('calls onEdit when the header Edit pencil is clicked', async () => {
    const user = userEvent.setup();
    const connector = makeConnector();
    render(<StorageConnectorCard connector={connector} {...handlers} />);

    await user.click(screen.getByRole('button', { name: 'Edit' }));
    expect(handlers.onEdit).toHaveBeenCalledWith(connector);
  });

  it('navigates to the detail page when Details is clicked', async () => {
    const user = userEvent.setup();
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    await user.click(screen.getByRole('button', { name: 'Details' }));
    expect(mockNavigate).toHaveBeenCalledWith(
      expect.objectContaining({ params: { connectorId: 'conn-001' } })
    );
    expect(handlers.onEdit).not.toHaveBeenCalled();
  });

  it('calls onUpgrade when Upgrade button is clicked', async () => {
    const user = userEvent.setup();
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} canUpgrade />);

    await user.click(screen.getByRole('button', { name: 'Upgrade' }));
    expect(handlers.onUpgrade).toHaveBeenCalledWith('conn-001');
  });

  it('colours the status badge from the connector status', () => {
    const { rerender } = render(
      <StorageConnectorCard connector={makeFeed({ status: 'error' })} {...handlers} />
    );

    expect(screen.getByText('Error', { selector: 'span' })).toHaveClass('bg-status-error-bg');

    rerender(<StorageConnectorCard connector={makeFeed({ status: 'active' })} {...handlers} />);
    expect(screen.getByText('Active', { selector: 'span' })).toHaveClass('bg-status-success-bg');
  });

  it('reads a paused connector as paused', () => {
    render(<StorageConnectorCard connector={makeFeed({ status: 'inactive' })} {...handlers} />);

    expect(screen.getAllByText('Paused').length).toBeGreaterThan(0);
  });

  it('renders syncing indicator when status is syncing', () => {
    render(<StorageConnectorCard connector={makeConnector({ status: 'syncing' })} {...handlers} />);

    const syncingElements = screen.getAllByText('Syncing');
    expect(syncingElements.length).toBeGreaterThanOrEqual(2);
  });

  it('renders without description when not provided', () => {
    render(
      <StorageConnectorCard connector={makeConnector({ description: undefined })} {...handlers} />
    );

    expect(screen.getByText('Production Media')).toBeTruthy();
    expect(screen.queryByText('Main production media bucket')).toBeNull();
  });

  it('renders all four tabs', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByRole('tab', { name: 'Overview' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Details' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Settings' })).toBeTruthy();
    expect(screen.getByRole('tab', { name: 'Activity' })).toBeTruthy();
  });

  it('has data-testid for card identification', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.getByTestId('storage-connector-card')).toBeTruthy();
  });

  describe('settings, labelled by the declaration', () => {
    it("shows the connector's identity on Details: the settings fixed at create", async () => {
      const user = userEvent.setup();
      render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);
      await user.click(screen.getByRole('tab', { name: 'Details' }));

      expect(row('bucketName')).toBe('Bucketprod-media-bucket');
      expect(row('bucketRegion')).toBe('Regionus-east-1');
      expect(row('uploadPermission')).toBe('UploadsRead and write');
      // Fixed but empty: a compact identity leaves it out.
      expect(row('prefix')).toBeNull();
      // Not part of the identity.
      expect(row('dedupStrategy')).toBeNull();
      expect(screen.getByText('s3#4.0.0')).toBeInTheDocument();
    });

    it('shows a connector of another type the same way, with its own declaration', async () => {
      const user = userEvent.setup();
      render(<StorageConnectorCard connector={makeFeed()} {...handlers} />);
      await user.click(screen.getByRole('tab', { name: 'Details' }));

      expect(row('integrationId')).toBe('Storeint-feed');
      expect(row('endpoint')).toBe(`Endpoint${FEED_ENDPOINT}`);
      // Not part of its identity.
      expect(row('pollSeconds')).toBeNull();
      expect(row('bucketName')).toBeNull();
    });

    it('lists every setting on Settings, with option labels rather than raw values', async () => {
      const user = userEvent.setup();
      render(
        <StorageConnectorCard
          connector={makeConnector({
            connectorRoleArn: 'arn:aws:iam::123456789012:role/ex-dev-connector-abc12345-role',
          })}
          {...handlers}
        />
      );
      await user.click(screen.getByRole('tab', { name: 'Settings' }));

      // The role the connector runs as: friendly name, full ARN on hover.
      expect(screen.getByText('Worker Role')).toBeTruthy();
      expect(screen.getByText('ex-dev-connector-abc12345-role')).toBeTruthy();
      expect(
        screen.getByTitle('arn:aws:iam::123456789012:role/ex-dev-connector-abc12345-role')
      ).toBeTruthy();
      expect(row('dedupStrategy')).toBe('Duplicate handlingLink and send for review');
      expect(screen.queryByText('link_and_review')).toBeNull();
      expect(row('maxConcurrency')).toBe('Maximum concurrency10');
      expect(row('prefixFilter.include')).toBe('Includemedia/');
      expect(row('prefixFilter.exclude')).toBe('Excludemedia/tmp/');
      // Every declared setting is listed; one with no value says so.
      expect(row('fullSyncSchedule')).toBe('Full sync scheduleNot set');
    });

    it('shows a cross-account access role as the setting it is', async () => {
      const user = userEvent.setup();
      const connector = makeConnector();
      render(
        <StorageConnectorCard
          connector={{
            ...connector,
            config: {
              ...connector.config,
              iamRoleArn: 'arn:aws:iam::111122223333:role/CustomerGrantedRole',
            },
          }}
          {...handlers}
        />
      );
      await user.click(screen.getByRole('tab', { name: 'Details' }));

      expect(row('iamRoleArn')).toBe(
        'Access rolearn:aws:iam::111122223333:role/CustomerGrantedRole'
      );
    });
  });

  describe('actions by capability, not by connector type', () => {
    it('offers no Sync and no uploads chip to a connector that declares neither', () => {
      render(<StorageConnectorCard connector={makeFeed()} {...handlers} canUpgrade />);

      expect(screen.queryByRole('button', { name: 'Sync' })).toBeNull();
      expect(screen.queryByText('Uploads On')).toBeNull();
      expect(screen.queryByText('Uploads Off')).toBeNull();
      // Upgrade is the platform's, for every connector with a newer version.
      expect(screen.getByRole('button', { name: 'Upgrade' })).toBeTruthy();
    });

    it('offers Sync to any connector that declares it', () => {
      render(
        <StorageConnectorCard
          connector={makeFeed({ capabilities: ['poll', 'sync'] })}
          {...handlers}
        />
      );

      expect(screen.getByRole('button', { name: 'Sync' })).toBeTruthy();
    });

    it('offers pause and resume to every connector', () => {
      render(
        <StorageConnectorCard connector={makeFeed()} {...handlers} onToggleActive={vi.fn()} />
      );

      expect(screen.getByRole('button', { name: 'Pause' })).toBeTruthy();
    });

    it('never offers to delete a connector Media Lake manages', () => {
      render(
        <StorageConnectorCard connector={makeConnector({ ownership: 'managed' })} {...handlers} />
      );

      expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull();
      expect(screen.getByRole('button', { name: 'Details' })).toBeTruthy();
    });
  });
});

describe('StorageConnectorCard affordance mirror', () => {
  afterEach(() => {
    cleanup();
  });

  it('hides every mutating action from a read-only user', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />, [
      'connectors:list',
      'connectors:read',
    ]);

    // Read-level affordances stay: Details button + clickable name.
    expect(screen.getByRole('button', { name: 'Details' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Production Media' })).toBeTruthy();
    // Mutations mirror the backend gates: none may be offered.
    expect(screen.queryByRole('button', { name: 'Upgrade' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Sync' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull();
  });

  it('hides read-level navigation from a list-only user', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />, ['connectors:list']);

    // The name stays visible but is plain text — no path into the detail page.
    expect(screen.getByText('Production Media')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Production Media' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Details' })).toBeNull();
  });

  it('shows sync but not edit/delete for a sync-only grant', () => {
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />, [
      'connectors:list',
      'connectors:read',
      'connectors:sync',
    ]);

    expect(screen.getByRole('button', { name: 'Sync' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull();
  });
});

describe('StorageConnectorCard — a connector that watches sources', () => {
  afterEach(() => {
    cleanup();
  });

  it('shows how many sources it watches instead of a queue, without polling', () => {
    render(<StorageConnectorCard connector={listRow(tamsConnector())} {...handlers} />);

    const sources = screen.getByTestId('connector-card-sources');
    expect(sources).toHaveTextContent('3');
    expect(sources).toHaveTextContent('CONNECTORS.CARD.SOURCES_LIVE');
    expect(screen.queryByText('Queue')).toBeNull();
    expect(sourcesRead).toHaveBeenCalledWith('conn-tams', { poll: false });
  });

  it('counts failing sources where a queue-fed connector shows its DLQ', () => {
    const original = sourcesRead.getMockImplementation();
    sourcesRead.mockImplementation(failingSources);
    try {
      render(<StorageConnectorCard connector={listRow(tamsConnector())} {...handlers} />);

      expect(screen.getByTestId('connector-card-sources-failing')).toHaveTextContent('1');
      expect(screen.queryByTestId('connector-card-dlq')).toBeNull();
      expect(screen.queryByText('DLQ')).toBeNull();
    } finally {
      if (original) sourcesRead.mockImplementation(original);
    }
  });

  it('offers no sync or uploads chip it does not declare', () => {
    render(<StorageConnectorCard connector={listRow(tamsConnector())} {...handlers} />);

    expect(screen.queryByRole('button', { name: 'Sync' })).toBeNull();
    expect(screen.queryByText('Uploads On')).toBeNull();
    expect(screen.queryByText('Uploads Off')).toBeNull();
  });

  it('reads no sources for a connector that does not declare them', () => {
    sourcesRead.mockClear();
    render(<StorageConnectorCard connector={makeConnector()} {...handlers} />);

    expect(screen.queryByTestId('connector-card-sources')).toBeNull();
    expect(screen.queryByTestId('connector-card-sources-failing')).toBeNull();
    expect(screen.getByText('Queue')).toBeTruthy();
    expect(sourcesRead).not.toHaveBeenCalled();
  });
});

describe('StorageConnectorCard — a connector without a queue', () => {
  afterEach(() => {
    cleanup();
  });

  it('shows no queue or DLQ numbers for a queue it does not have', () => {
    render(<StorageConnectorCard connector={makeFeed()} {...handlers} />);

    expect(screen.queryByText('Queue')).toBeNull();
    expect(screen.queryByTestId('connector-card-dlq')).toBeNull();
  });
});

describe('StorageConnectorCard — a connector being created', () => {
  const provisioning = () =>
    makeConnector({
      status: 'provisioning',
      provisioning: { state: 'running', step: 4, totalSteps: 9, stepKey: 'queue_worker_role' },
    });

  it('shows a small progress bar and "Setting up… step N of M" in place of the stats', () => {
    render(
      <StorageConnectorCard
        connector={provisioning()}
        onSync={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onUpgrade={vi.fn()}
      />
    );

    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '33');
    expect(screen.getByTestId('connector-card-provisioning')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-card-dlq')).toBeNull();
  });

  it('offers none of the actions the API refuses', () => {
    render(
      <StorageConnectorCard
        connector={provisioning()}
        onSync={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onUpgrade={vi.fn()}
        canUpgrade
        onToggleActive={vi.fn()}
      />
    );

    for (const name of ['Sync', 'Upgrade', 'Pause', 'Resume', 'Edit', 'Delete']) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
    expect(screen.getByRole('button', { name: 'Details' })).toBeInTheDocument();
  });

  it('says "Setup failed" for a creation that failed, and still lets it be deleted', () => {
    render(
      <StorageConnectorCard
        connector={makeConnector({
          status: 'error',
          provisioning: {
            state: 'failed',
            step: 4,
            totalSteps: 9,
            error: { code: 'X', message: 'broke' },
          },
        })}
        onSync={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onUpgrade={vi.fn()}
      />
    );

    expect(screen.getByTestId('connector-card-setup-failed')).toHaveTextContent(
      'CONNECTORS.PROVISIONING.LIST_FAILED'
    );
    expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument();
  });
});

describe('StorageConnectorCard — a connector waiting for its setup', () => {
  const waiting = () => makeConnector({ status: 'awaiting_setup' });

  const renderWaiting = () =>
    render(
      <StorageConnectorCard
        connector={waiting()}
        onSync={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onUpgrade={vi.fn()}
        onToggleActive={vi.fn()}
      />
    );

  it('is labelled "waiting for setup" and says what to do', () => {
    renderWaiting();

    expect(screen.getByText('CONNECTORS.STATUS_AWAITING_SETUP')).toBeInTheDocument();
    expect(screen.getByTestId('connector-card-awaiting-setup')).toHaveTextContent(
      'CONNECTORS.SETUP.CARD_NOTE'
    );
  });

  it('offers no sync, pause or resume, which the API refuses with 409', () => {
    renderWaiting();

    for (const name of ['Sync', 'Pause', 'Resume']) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });

  it('still lets the connector be edited, opened and deleted', () => {
    renderWaiting();

    expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Delete' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Details' })).toBeInTheDocument();
  });

  it('an active connector of the same shape keeps all three controls', () => {
    render(
      <StorageConnectorCard
        connector={makeConnector({ status: 'active' })}
        onSync={vi.fn()}
        onEdit={vi.fn()}
        onDelete={vi.fn()}
        onUpgrade={vi.fn()}
        onToggleActive={vi.fn()}
      />
    );

    for (const name of ['Sync', 'Pause']) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument();
    }
  });
});
