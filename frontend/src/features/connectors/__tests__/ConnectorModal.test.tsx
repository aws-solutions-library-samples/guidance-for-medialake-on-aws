/**
 * The create wizard, rendered from the catalog's declarations.
 *
 * Driven by the real S3 4.0.0 declaration and a made-up second type (see
 * catalogFixtures): the wizard knows no type, so what these pin is that it renders
 * whatever a type declares, gates on the declared schema, and sends `{name,
 * description, connectorType, config}` — and that a refusal lands beside the setting
 * it names.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '@/shared/api';
import type { ConnectorTypeEntry } from '../types';
import {
  FEED_ENDPOINT,
  FEED_ENTRY,
  S3_ENTRY,
  TAMS_DECLARED_ENTRY,
  TAMS_ENTRY,
  UNDECLARED_ENTRY,
} from './catalogFixtures';

const mockGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

// The review names the bound store; the integrations service is not under test.
vi.mock('@/features/integrations/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/integrations/api')>()),
  useIntegration: (id: string | null | undefined) => ({
    data: id === 'int-feed' ? { integrationId: 'int-feed', name: 'News store' } : undefined,
  }),
}));

const useConnectorCatalogMock = vi.fn();
vi.mock('../api', () => ({
  useConnectorCatalog: () => useConnectorCatalogMock(),
}));

// The integration picker has its own suite: here it binds one of two stores.
vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: ({
    onSelect,
    label,
  }: {
    onSelect: (id: string) => void;
    label?: string;
  }) => (
    <div data-testid="integration-picker" data-label={label}>
      <button type="button" onClick={() => onSelect('int-feed')}>
        select-feed-integration
      </button>
      <button type="button" onClick={() => onSelect('int-other')}>
        select-other-integration
      </button>
    </div>
  ),
}));

vi.mock('framer-motion', () => ({
  AnimatePresence: ({ children }: { children: React.ReactNode }) => children,
  motion: {
    div: ({ children, ...props }: Record<string, unknown>) => {
      const rest = { ...props };
      for (const key of ['variants', 'initial', 'animate', 'exit', 'transition']) {
        delete rest[key];
      }
      return <div {...rest}>{children as React.ReactNode}</div>;
    },
  },
}));

import { ConnectorModal } from '../components/ConnectorModal';

type User = ReturnType<typeof userEvent.setup>;

const BUCKETS = [
  {
    name: 'media-bucket',
    region: 'eu-west-1',
    accountId: '123456789012',
    source: 'primary',
    createdAt: '2026-01-01T00:00:00Z',
    alreadyConnected: false,
  },
];
function routeGet(url: string) {
  if (url.startsWith('connectors/available-buckets')) {
    return Promise.resolve({ data: { items: BUCKETS } });
  }
  return Promise.reject(new Error(`unexpected GET ${url}`));
}

function renderWizard(onCreate = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorModal isOpen onClose={vi.fn()} onCreate={onCreate} />
    </QueryClientProvider>
  );
  return { onCreate };
}

const next = () => screen.getByRole('button', { name: 'Next' });
const create = () => screen.getByTestId('connector-modal-create-btn');

/** The text of one review row (label and value), by setting path. */
const reviewRow = (path: string) =>
  document.querySelector(`[data-setting="${path}"]`)?.textContent ?? null;

async function pick(user: User, field: RegExp, option: string) {
  await user.click(await screen.findByRole('button', { name: field }));
  await user.click(await screen.findByRole('option', { name: option }));
}

/** Choose S3, name it, pick the bucket: the smallest valid S3 settings. */
async function fillS3(user: User) {
  await user.click(screen.getByText('Amazon S3'));
  await user.click(next());
  await user.type(screen.getByTestId('connector-modal-name'), 'Media');
  await pick(user, /^Bucket/, 'media-bucket');
}

beforeEach(() => {
  mockGet.mockImplementation(routeGet);
  useConnectorCatalogMock.mockReturnValue({
    data: [S3_ENTRY, FEED_ENTRY, UNDECLARED_ENTRY],
    isLoading: false,
  });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('type step', () => {
  it('offers exactly the declared types the catalog has', () => {
    renderWizard();

    expect(screen.getByText('Amazon S3')).toBeInTheDocument();
    // Every type reads as the catalog names it: the frontend keeps no list.
    expect(screen.getByText('Feed')).toBeInTheDocument();
    // On the catalog, but not on the declared model: it cannot be created.
    expect(screen.queryByText('legacy-connector')).not.toBeInTheDocument();
  });

  it("names a type without a display name by the catalog's package name", () => {
    useConnectorCatalogMock.mockReturnValue({
      data: [
        {
          ...S3_ENTRY,
          connectorType: 'ftp',
          name: 'ftp-connector',
          displayName: '',
          description: 'FTP',
        },
      ],
      isLoading: false,
    });
    renderWizard();

    expect(screen.getByText('ftp-connector')).toBeInTheDocument();
    expect(screen.getByText('FTP')).toBeInTheDocument();
  });

  it('says so when no type can be created', () => {
    useConnectorCatalogMock.mockReturnValue({ data: [UNDECLARED_ENTRY], isLoading: false });
    renderWizard();

    expect(screen.getByTestId('connector-modal-no-providers')).toBeInTheDocument();
    expect(next()).toBeDisabled();
  });
});

describe('S3 4.0.0, rendered from its declaration', () => {
  it('renders the declared settings, fills region and account from the bucket, and creates config', async () => {
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await user.click(screen.getByText('Amazon S3'));
    await user.click(next());
    // Every declared top-level setting, from the declaration — none is S3 code.
    for (const label of [/^Region/, /^Account/, /^Prefix/, /^Access role/]) {
      expect(screen.getByRole('textbox', { name: label })).toBeInTheDocument();
    }
    expect(screen.getByRole('group', { name: /Key filter/ })).toBeInTheDocument();
    expect(next()).toBeDisabled();

    await user.type(screen.getByTestId('connector-modal-name'), 'Media');
    expect(next()).toBeDisabled(); // the bucket is required
    await pick(user, /^Bucket/, 'media-bucket');

    expect(screen.getByRole('textbox', { name: /^Region/ })).toHaveValue('eu-west-1');
    expect(screen.getByRole('textbox', { name: /^Account/ })).toHaveValue('123456789012');

    await user.click(screen.getByRole('button', { name: 'Add an entry to Include' }));
    await user.type(screen.getByRole('textbox', { name: 'Include 1' }), 'media/');
    await user.click(next());

    expect(screen.getByTestId('connector-modal-review')).toBeInTheDocument();
    expect(reviewRow('bucketName')).toBe('Bucketmedia-bucket');
    expect(reviewRow('bucketRegion')).toBe('Regioneu-west-1');
    expect(reviewRow('bucketAccountId')).toBe('Account123456789012');
    expect(reviewRow('uploadPermission')).toBe('UploadsRead only');
    expect(reviewRow('prefixFilter.include')).toBe('Includemedia/');
    expect(reviewRow('dedupStrategy')).toBe('Duplicate handlingLink and send for review');
    // An empty optional setting is not sent, and not listed.
    for (const empty of ['prefix', 'iamRoleArn', 'maxConcurrency', 'fullSyncSchedule']) {
      expect(reviewRow(empty)).toBeNull();
    }
    expect(reviewRow('prefixFilter.exclude')).toBeNull();

    await user.click(create());

    expect(onCreate).toHaveBeenCalledTimes(1);
    expect(onCreate.mock.calls[0]![0]).toEqual({
      idempotencyKey: expect.any(String),
      name: 'Media',
      description: undefined,
      connectorType: 's3',
      config: {
        bucketName: 'media-bucket',
        bucketRegion: 'eu-west-1',
        bucketAccountId: '123456789012',
        uploadPermission: 'read_only',
        prefixFilter: { include: ['media/'], exclude: [] },
        dedupStrategy: 'link_and_review',
      },
    });
  }, 20_000);

  it('gates Next on the declared schema and marks the setting that fails it', async () => {
    const user = userEvent.setup();
    renderWizard();
    await fillS3(user);
    expect(next()).toBeEnabled();

    const schedule = screen.getByRole('textbox', { name: /^Full sync schedule/ });
    await user.type(schedule, 'every day');
    expect(next()).toBeDisabled();
    expect(schedule).toHaveAccessibleDescription(/Not in the expected format\./);

    await user.clear(schedule);
    await user.type(schedule, '0 3 * * ? *');
    expect(next()).toBeEnabled();

    // Emptied again, an optional setting is simply not set.
    await user.clear(schedule);
    expect(next()).toBeEnabled();

    const concurrency = screen.getByRole('spinbutton', { name: /^Maximum concurrency/ });
    await user.type(concurrency, '1');
    expect(next()).toBeDisabled();
    expect(concurrency).toHaveAccessibleDescription(/At least 2\./);
    await user.clear(concurrency);
    await user.type(concurrency, '8');
    expect(next()).toBeEnabled();
  }, 20_000);

  it('requires a name', async () => {
    const user = userEvent.setup();
    renderWizard();
    await fillS3(user);

    await user.clear(screen.getByTestId('connector-modal-name'));
    expect(next()).toBeDisabled();
  });

  it('keeps what was entered when coming back to the settings', async () => {
    const user = userEvent.setup();
    renderWizard();
    await fillS3(user);
    await user.type(screen.getByRole('textbox', { name: /^Prefix/ }), 'incoming/');
    await user.click(next());
    await user.click(screen.getByRole('button', { name: 'Back' }));

    expect(screen.getByTestId('connector-modal-name')).toHaveValue('Media');
    expect(screen.getByRole('textbox', { name: /^Prefix/ })).toHaveValue('incoming/');
    expect(screen.getByRole('textbox', { name: /^Region/ })).toHaveValue('eu-west-1');
  });
});

describe('another type, rendered from its own declaration', () => {
  it("renders that type's settings and defaults, and sends them under its type", async () => {
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await user.click(screen.getByText('Feed'));
    await user.click(next());
    // None of S3's settings: the form is the chosen type's declaration.
    expect(screen.queryByRole('button', { name: /^Bucket/ })).not.toBeInTheDocument();
    expect(screen.getByRole('spinbutton', { name: /^Poll interval/ })).toHaveValue(60);

    await user.type(screen.getByTestId('connector-modal-name'), 'Newsroom');
    expect(next()).toBeDisabled(); // the store and endpoint are required
    await user.click(screen.getByText('select-feed-integration'));
    await user.type(screen.getByRole('textbox', { name: /^Endpoint/ }), 'not-a-url');
    expect(next()).toBeDisabled();
    await user.clear(screen.getByRole('textbox', { name: /^Endpoint/ }));
    await user.type(screen.getByRole('textbox', { name: /^Endpoint/ }), FEED_ENDPOINT);
    expect(next()).toBeEnabled();

    await user.click(next());
    // The review reads the store by name.
    expect(await screen.findByText('News store')).toBeInTheDocument();
    expect(reviewRow('endpoint')).toBe(`Endpoint${FEED_ENDPOINT}`);
    await user.click(create());

    expect(onCreate.mock.calls[0]![0]).toEqual({
      idempotencyKey: expect.any(String),
      name: 'Newsroom',
      description: undefined,
      connectorType: 'feed',
      config: { integrationId: 'int-feed', endpoint: FEED_ENDPOINT, pollSeconds: 60 },
    });
  }, 20_000);

  it('starts another type from its own defaults when the type changes', async () => {
    const user = userEvent.setup();
    renderWizard();
    await fillS3(user);
    await user.click(screen.getByRole('button', { name: 'Back' }));
    await user.click(screen.getByText('Feed'));
    await user.click(next());

    expect(screen.queryByRole('button', { name: /^Bucket/ })).not.toBeInTheDocument();
    expect(screen.getByRole('spinbutton', { name: /^Poll interval/ })).toHaveValue(60);
  });
});

describe('a live-source type (TAMS-like: poll, sources, read_range)', () => {
  beforeEach(() => {
    useConnectorCatalogMock.mockReturnValue({
      data: [S3_ENTRY, TAMS_ENTRY],
      isLoading: false,
    });
  });

  it('renders the store picker and the completion setting, and creates with the defaults', async () => {
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await user.click(screen.getByText('TAMS media store'));
    await user.click(next());
    // Nothing of S3: no bucket, no key filter.
    expect(screen.queryByRole('button', { name: /^Bucket/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('group', { name: /Key filter/ })).not.toBeInTheDocument();
    expect(screen.getByRole('spinbutton', { name: /^Complete after/ })).toHaveValue(3600);

    await user.type(screen.getByTestId('connector-modal-name'), 'Studio store');
    expect(next()).toBeDisabled(); // the store is required
    await user.click(screen.getByText('select-feed-integration'));
    expect(next()).toBeEnabled();
    await user.click(next());
    await user.click(create());

    expect(onCreate.mock.calls[0]![0]).toEqual({
      idempotencyKey: expect.any(String),
      name: 'Studio store',
      description: undefined,
      connectorType: 'tams',
      config: { integrationId: 'int-feed', completeAfterSeconds: 3600 },
    });
  }, 20_000);

  it('refuses a completion period under its declared minimum', async () => {
    const user = userEvent.setup();
    renderWizard();
    await user.click(screen.getByText('TAMS media store'));
    await user.click(next());
    await user.type(screen.getByTestId('connector-modal-name'), 'Studio store');
    await user.click(screen.getByText('select-feed-integration'));

    const period = screen.getByRole('spinbutton', { name: /^Complete after/ });
    await user.clear(period);
    await user.type(period, '30');
    expect(next()).toBeDisabled();
    expect(period).toHaveAccessibleDescription(/At least 60\./);

    await user.clear(period);
    await user.type(period, '600');
    expect(next()).toBeEnabled();
  }, 20_000);
});

describe('TAMS: create TAMS sources for derived assets', () => {
  beforeEach(() => {
    useConnectorCatalogMock.mockReturnValue({
      data: [S3_ENTRY, TAMS_DECLARED_ENTRY],
      isLoading: false,
    });
  });

  const pickers = () =>
    screen.getAllByTestId('integration-picker').map((picker) => picker.dataset.label);

  it('is off by default and asks for the write integration only once it is on', async () => {
    const user = userEvent.setup();
    const { onCreate } = renderWizard();
    await user.click(screen.getByText('TAMS media store'));
    await user.click(next());

    const toggle = screen.getByRole('checkbox', { name: 'Create TAMS sources for derived assets' });
    expect(toggle).not.toBeChecked();
    expect(pickers()).toHaveLength(1);

    await user.click(toggle);
    expect(pickers()).toEqual([expect.any(String), 'Write integration']);

    await user.type(screen.getByTestId('connector-modal-name'), 'Studio store');
    const [store, write] = screen.getAllByTestId('integration-picker');
    await user.click(within(store!).getByText('select-feed-integration'));
    await user.click(within(write!).getByText('select-other-integration'));
    await user.click(next());
    await user.click(create());

    expect(onCreate.mock.calls[0]![0].config).toEqual({
      integrationId: 'int-feed',
      completeAfterSeconds: 3600,
      createDerivedAssetSources: true,
      writeIntegrationId: 'int-other',
    });
  }, 20_000);

  it("shows a refused write integration beside its field, in the reason's words", async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockRejectedValue(
      new ApiError({
        status: 400,
        error: {
          code: 'WRITE_INTEGRATION_INVALID',
          message: 'The write integration failed its connection test: scopes lack tams-api/write',
          correlationId: 'corr-3',
          timestamp: '2026-11-08T00:00:00Z',
          details: [
            {
              field: 'writeIntegrationId',
              reason: 'SCOPE_MISSING',
              message:
                'The write integration failed its connection test: scopes lack tams-api/write',
            },
          ] as unknown as Record<string, unknown>,
        },
      })
    );
    renderWizard(onCreate);
    await user.click(screen.getByText('TAMS media store'));
    await user.click(next());
    await user.click(
      screen.getByRole('checkbox', { name: 'Create TAMS sources for derived assets' })
    );
    await user.type(screen.getByTestId('connector-modal-name'), 'Studio store');
    const [store, write] = screen.getAllByTestId('integration-picker');
    await user.click(within(store!).getByText('select-feed-integration'));
    await user.click(within(write!).getByText('select-other-integration'));
    await user.click(next());
    await user.click(create());

    expect(
      await screen.findByText('This integration lacks the scopes this connector needs')
    ).toBeInTheDocument();
    expect(screen.getByTestId('connector-modal-settings')).toBeInTheDocument();
  }, 20_000);
});

describe('a refused create', () => {
  const refusal = (status: number, code: string, details?: unknown) =>
    new ApiError({
      status,
      error: {
        code,
        message: 'The settings do not satisfy the declaration',
        correlationId: 'corr-1',
        timestamp: '2026-10-19T00:00:00Z',
        details: details as Record<string, unknown> | undefined,
      },
    });

  it('shows each problem beside the setting it names, and the rest as a list', async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockRejectedValue(
      refusal(400, 'INVALID_CONFIG', [
        { field: 'prefixFilter.include.0', message: 'is not a valid pattern' },
        { field: 'bogus', message: 'is not a setting' },
      ])
    );
    renderWizard(onCreate);
    await fillS3(user);
    await user.click(screen.getByRole('button', { name: 'Add an entry to Include' }));
    await user.type(screen.getByRole('textbox', { name: 'Include 1' }), '[[');
    await user.click(next());
    await user.click(create());

    // Back on the settings, where the setting can be fixed.
    expect(await screen.findByText('is not a valid pattern')).toBeInTheDocument();
    expect(screen.getByTestId('connector-modal-settings')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('bogus: is not a setting');

    // Changing the refused settings retires what was said about them.
    await user.clear(screen.getByRole('textbox', { name: 'Include 1' }));
    await user.type(screen.getByRole('textbox', { name: 'Include 1' }), 'media/');
    expect(screen.queryByText('is not a valid pattern')).not.toBeInTheDocument();
  }, 20_000);

  it("states a refusal that names no setting in the server's words", async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockRejectedValue(
      new ApiError({
        status: 409,
        error: {
          code: 'CONNECTOR_OVERLAP',
          message: 'media-bucket is already watched by "Archive"',
          correlationId: 'corr-2',
          timestamp: '2026-10-19T00:00:00Z',
        },
      })
    );
    renderWizard(onCreate);
    await fillS3(user);
    await user.click(next());
    await user.click(create());

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'media-bucket is already watched by "Archive"'
    );
    expect(screen.getByTestId('connector-modal-review')).toBeInTheDocument();
  });
});

describe('the Idempotency-Key of a create', () => {
  it('is one per wizard open and is the same on every send of that create', async () => {
    const user = userEvent.setup();
    const onCreate = vi
      .fn()
      .mockRejectedValueOnce(new Error('timed out'))
      .mockResolvedValue(undefined);
    renderWizard(onCreate);

    await fillS3(user);
    await user.click(next());
    await user.click(create());
    // The create failed (a timeout, say): pressing Create again sends the same key.
    await user.click(await screen.findByTestId('connector-modal-create-btn'));

    expect(onCreate).toHaveBeenCalledTimes(2);
    const [first, second] = onCreate.mock.calls.map((call) => call[0].idempotencyKey);
    expect(first).toEqual(expect.any(String));
    expect(second).toBe(first);
  }, 20_000);

  it('is new for each open of the wizard', async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockResolvedValue(undefined);
    renderWizard(onCreate);
    await fillS3(user);
    await user.click(next());
    await user.click(create());
    cleanup();

    renderWizard(onCreate);
    await fillS3(user);
    await user.click(next());
    await user.click(create());

    const [first, second] = onCreate.mock.calls.map((call) => call[0].idempotencyKey);
    expect(second).not.toBe(first);
  }, 20_000);
});

describe('a type that lands its copies in its own bucket', () => {
  const LANDING_ENTRY = {
    ...FEED_ENTRY,
    connectorType: 'made-up-landing',
    displayName: 'Made-up landing',
    version: '2.0.0',
    landingBucket: { ingest: { connector: 'made-up-landing', version: '2.0.0' } },
    sourceStorage: { provider: 'made-up' },
  };

  it('shows only its own settings: no destination connector and no path, and reads no connector list', async () => {
    useConnectorCatalogMock.mockReturnValue({ data: [LANDING_ENTRY], isLoading: false });
    const user = userEvent.setup();
    renderWizard();

    await user.click(screen.getByText('Made-up landing'));
    await user.click(next());

    expect(screen.getByRole('textbox', { name: /^Endpoint/ })).toBeInTheDocument();
    expect(screen.queryByText(/destination/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Loading the connectors/i)).not.toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalledWith(expect.stringMatching(/^connectors(\?|$)/));
  });

  it('sends exactly the settings the declaration names', async () => {
    useConnectorCatalogMock.mockReturnValue({ data: [LANDING_ENTRY], isLoading: false });
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await user.click(screen.getByText('Made-up landing'));
    await user.click(next());
    await user.type(screen.getByTestId('connector-modal-name'), 'Landing');
    await user.click(screen.getByRole('textbox', { name: /^Endpoint/ }));
    await user.paste('https://feed.example.test/v1');
    await user.click(screen.getByText('select-feed-integration'));
    await user.click(next());
    await user.click(create());

    const sent = onCreate.mock.calls[0][0];
    expect(Object.keys(sent.config).sort()).toEqual(['endpoint', 'integrationId', 'pollSeconds']);
  }, 20_000);
});

describe('settings typed back after the customer-side setup (setup.outputs)', () => {
  // A made-up type whose setup names one output. The output is declared required, so the
  // wizard asking for it (or validating it) would block Next.
  const SETUP_ENTRY = {
    ...FEED_ENTRY,
    connectorType: 'made-up-setup',
    displayName: 'Made-up setup',
    parameters: [
      ...FEED_ENTRY.parameters,
      { name: 'returnedId', type: 'text', label: 'Returned ID', required: true },
    ],
    configSchema: {
      ...FEED_ENTRY.configSchema,
      properties: {
        ...(FEED_ENTRY.configSchema?.properties as Record<string, unknown>),
        returnedId: { type: 'string', pattern: '^[0-9a-f-]{36}$' },
      },
      required: ['integrationId', 'endpoint', 'returnedId'],
    },
    defaults: { pollSeconds: 60, returnedId: 'from-a-default' },
    setup: {
      kind: 'file',
      path: 'customer/',
      values: [],
      secrets: [],
      outputs: ['returnedId'],
    },
  } as ConnectorTypeEntry;

  async function fillAndReview(user: User, typeLabel: string) {
    await user.click(screen.getByText(typeLabel));
    await user.click(next());
    await user.type(screen.getByTestId('connector-modal-name'), 'Later');
    await user.click(screen.getByRole('textbox', { name: /^Endpoint/ }));
    await user.paste('https://feed.example.test/v1');
    await user.click(screen.getByText('select-feed-integration'));
  }

  it('does not render, send or require an output, and says so once on the review', async () => {
    useConnectorCatalogMock.mockReturnValue({ data: [SETUP_ENTRY], isLoading: false });
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await fillAndReview(user, 'Made-up setup');
    expect(screen.queryByRole('textbox', { name: /^Returned ID/ })).not.toBeInTheDocument();
    // Required in the declaration, but not asked for: Next is open without it.
    expect(next()).toBeEnabled();
    await user.click(next());

    const notes = screen.getAllByTestId('connector-modal-review-later');
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveTextContent('Returned ID');
    expect(reviewRow('returnedId')).toBeNull();

    await user.click(create());
    const sent = onCreate.mock.calls[0][0];
    // Not sent, even though the declared defaults carry a value for it.
    expect(Object.keys(sent.config).sort()).toEqual(['endpoint', 'integrationId', 'pollSeconds']);
  }, 20_000);

  it('a type without outputs asks for every setting and has no note', async () => {
    const WITHOUT = {
      ...SETUP_ENTRY,
      connectorType: 'made-up-plain',
      displayName: 'Made-up plain',
      defaults: { pollSeconds: 60 },
      setup: null,
    } as ConnectorTypeEntry;
    useConnectorCatalogMock.mockReturnValue({ data: [WITHOUT], isLoading: false });
    const user = userEvent.setup();
    const { onCreate } = renderWizard();

    await fillAndReview(user, 'Made-up plain');
    const field = screen.getByRole('textbox', { name: /^Returned ID/ });
    // Required and empty: Next stays closed until it is filled.
    expect(next()).toBeDisabled();
    await user.click(field);
    await user.paste('0f8fad5b-d9cb-469f-a165-70867728950e');
    expect(next()).toBeEnabled();
    await user.click(next());

    expect(screen.queryByTestId('connector-modal-review-later')).not.toBeInTheDocument();
    await user.click(create());
    expect(onCreate.mock.calls[0][0].config.returnedId).toBe(
      '0f8fad5b-d9cb-469f-a165-70867728950e'
    );
  }, 20_000);
});
