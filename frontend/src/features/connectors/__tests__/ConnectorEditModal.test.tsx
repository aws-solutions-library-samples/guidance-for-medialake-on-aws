/**
 * ConnectorEditModal — one settings form from the declaration of the version a
 * connector runs.
 *
 * Pinned: it hydrates from the detail (a list row once seeded the form with fabricated
 * defaults that then SAVED, wiping live settings), the settings fixed at create are
 * read-only and never sent, and a save is a JSON merge patch over the stored settings —
 * every mutable setting's current value, `null` for one the person cleared.
 */

import { describe, it, expect, vi, afterEach, beforeEach, type Mock } from 'vitest';
import { render, cleanup, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '@/shared/api';
import type { Connector, ConnectorDetail, UpdateConnectorInput } from '../types';
import {
  FEED_ENDPOINT,
  feedConnector,
  listRow,
  s3Connector,
  tamsDerivedConnector,
} from './catalogFixtures';

const mockGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

const useConnectorMock = vi.fn();
vi.mock('../api', () => ({
  useConnector: (id: string) => useConnectorMock(id),
}));

const pickerProps = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: (props: Record<string, unknown>) => {
    pickerProps.current = props;
    return <div data-testid="integration-picker" data-label={String(props.label ?? '')} />;
  },
}));

import { ConnectorEditModal } from '../components/ConnectorEditModal';

function routeGet(url: string) {
  if (url.startsWith('connectors/available-buckets')) {
    return Promise.resolve({
      data: { items: [{ name: 'prod-media-bucket', region: 'us-east-1', accountId: '1' }] },
    });
  }
  return Promise.reject(new Error(`unexpected GET ${url}`));
}

function renderModal(
  detail: ConnectorDetail | undefined,
  {
    onSave = vi.fn(),
    onClose = vi.fn(),
    isOpen = true,
    row,
  }: {
    onSave?: Mock<(updates: UpdateConnectorInput) => void | Promise<unknown>>;
    onClose?: Mock<() => void>;
    isOpen?: boolean;
    row?: Connector;
  } = {}
) {
  useConnectorMock.mockReturnValue({ data: detail });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorEditModal
        // Deliberately the list row — what the fleet card passes.
        connector={row ?? listRow(detail ?? s3Connector())}
        isOpen={isOpen}
        onClose={onClose}
        onSave={onSave}
      />
    </QueryClientProvider>
  );
  return { onSave, onClose };
}

const save = () => screen.getByTestId('connector-save-btn');

beforeEach(() => {
  mockGet.mockImplementation(routeGet);
  pickerProps.current = {};
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('ConnectorEditModal detail hydration', () => {
  it('shows a loader (never the form) until the detail arrives', () => {
    renderModal(undefined, { row: listRow(s3Connector()) });

    expect(screen.getByTestId('connector-edit-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('connector-edit-modal')).not.toBeInTheDocument();
    // The detail query was issued for the right connector.
    expect(useConnectorMock).toHaveBeenCalledWith('conn-s3');
  });

  it('does not fetch while closed', () => {
    renderModal(undefined, { isOpen: false, row: listRow(s3Connector()) });
    expect(useConnectorMock).toHaveBeenCalledWith('');
  });

  it('seeds the form from the stored settings and saves them, not fabricated defaults', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(s3Connector());

    await user.click(save());

    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave.mock.calls[0]![0]).toEqual({
      name: 'Production Media',
      description: 'Main production media bucket',
      // Every mutable setting's current value; the identity is never sent, and a
      // setting that was never set and still is not is left out.
      config: {
        prefixFilter: { include: ['media/'], exclude: ['media/tmp/'] },
        dedupStrategy: 'link_and_review',
        maxConcurrency: 10,
      },
      // An S3 connector always sends the platform's own policy beside its declared
      // settings; with nothing stored these are the defaults the form shows.
      versionRetention: { mode: 'inherit' },
      importHistory: false,
      tiering: {
        enabled: false,
        classes: { online: 'STANDARD', nearline: 'GLACIER_IR', offline: 'DEEP_ARCHIVE' },
      },
    });
  });
});

describe('ConnectorEditModal for an S3 connector', () => {
  it('shows the identity read-only and the rest editable', async () => {
    renderModal(s3Connector());

    for (const name of [/^Region/, /^Account/, /^Prefix/, /^Access role/]) {
      expect(screen.getByRole('textbox', { name })).toBeDisabled();
    }
    expect(screen.getByRole('textbox', { name: /^Region/ })).toHaveValue('us-east-1');
    expect(await screen.findByRole('button', { name: /Bucket/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: /Uploads/ })).toBeDisabled();

    expect(screen.getByRole('button', { name: /Duplicate handling/ })).toBeEnabled();
    expect(screen.getByRole('spinbutton', { name: /^Maximum concurrency/ })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Include 1' })).toHaveValue('media/');
    expect(screen.getByRole('textbox', { name: 'Exclude 1' })).toHaveValue('media/tmp/');
    expect(screen.getByTestId('connector-edit-fixed-hint')).toBeInTheDocument();
  });

  it('sends null for a setting the person cleared, so it returns to its default', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(s3Connector());

    await user.clear(screen.getByRole('spinbutton', { name: /^Maximum concurrency/ }));
    await user.click(screen.getByRole('button', { name: 'Remove Exclude 1' }));
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config).toEqual({
      prefixFilter: { include: ['media/'], exclude: [] },
      dedupStrategy: 'link_and_review',
      maxConcurrency: null,
    });
  });

  it('clears the whole key filter when every pattern is removed', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(s3Connector());

    await user.click(screen.getByRole('button', { name: 'Remove Include 1' }));
    await user.click(screen.getByRole('button', { name: 'Remove Exclude 1' }));
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config!.prefixFilter).toBeNull();
  });

  it('sends a changed setting and a newly set one', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(s3Connector());

    await user.type(screen.getByRole('textbox', { name: /^Full sync schedule/ }), '0 3 * * ? *');
    await user.click(screen.getByRole('button', { name: 'Add an entry to Include' }));
    await user.type(screen.getByRole('textbox', { name: 'Include 2' }), 'raw/');
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config).toMatchObject({
      fullSyncSchedule: '0 3 * * ? *',
      prefixFilter: { include: ['media/', 'raw/'], exclude: ['media/tmp/'] },
    });
  });

  it('will not save a setting the declaration refuses', async () => {
    const user = userEvent.setup();
    renderModal(s3Connector());

    await user.type(screen.getByRole('textbox', { name: /^Full sync schedule/ }), 'nightly');
    expect(save()).toBeDisabled();
  });

  it('keeps the dialog open and shows a refused setting beside it', async () => {
    const user = userEvent.setup();
    const onSave = vi.fn().mockRejectedValue(
      new ApiError({
        status: 400,
        error: {
          code: 'INVALID_CONFIG',
          message: 'The settings do not satisfy the declaration',
          correlationId: 'c',
          timestamp: 't',
          details: [
            { field: 'maxConcurrency', message: 'exceeds this account’s limit' },
          ] as unknown as Record<string, unknown>,
        },
      })
    );
    const onClose = vi.fn();
    renderModal(s3Connector(), { onSave, onClose });

    await user.click(save());

    expect(await screen.findByText('exceeds this account’s limit')).toBeInTheDocument();
    expect(
      screen.getByRole('spinbutton', { name: /^Maximum concurrency/ })
    ).toHaveAccessibleDescription(/exceeds this account’s limit/);
    expect(onClose).not.toHaveBeenCalled();
  });

  it('reads a refusal while the store webhook is moving in the user language', async () => {
    const user = userEvent.setup();
    const onSave = vi.fn().mockRejectedValue(
      new ApiError({
        status: 409,
        error: {
          code: 'WEBHOOK_TRANSITION_IN_PROGRESS',
          message: 'server text',
          correlationId: 'c',
          timestamp: 't',
        },
      })
    );
    renderModal(s3Connector(), { onSave });

    await user.click(save());

    expect(
      await screen.findByText(
        'The store webhook is being set up or turned off. Try again when it has finished.'
      )
    ).toBeInTheDocument();
    expect(screen.queryByText('server text')).not.toBeInTheDocument();
  });

  it('closes after a successful save', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    renderModal(s3Connector(), { onSave: vi.fn().mockResolvedValue(undefined), onClose });

    await user.click(save());

    await vi.waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });
});

describe('ConnectorEditModal for a connector of another type', () => {
  it("shows that type's identity read-only and its other settings editable", () => {
    renderModal(feedConnector());

    expect(pickerProps.current).toMatchObject({ value: 'int-feed', isDisabled: true });
    expect(screen.getByRole('textbox', { name: /^Endpoint/ })).toBeDisabled();
    expect(screen.getByRole('textbox', { name: /^Endpoint/ })).toHaveValue(FEED_ENDPOINT);
    expect(screen.getByRole('spinbutton', { name: /^Poll interval/ })).toBeEnabled();
    // None of S3's settings.
    expect(screen.queryByRole('button', { name: /^Bucket/ })).not.toBeInTheDocument();
  });

  it('sends the edited settings and never the identity', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(feedConnector());

    const interval = screen.getByRole('spinbutton', { name: /^Poll interval/ });
    await user.clear(interval);
    await user.type(interval, '5');
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config).toEqual({ pollSeconds: 5 });
  });

  it('will not save a setting its declaration refuses', async () => {
    const user = userEvent.setup();
    renderModal(feedConnector());

    const interval = screen.getByRole('spinbutton', { name: /^Poll interval/ });
    await user.clear(interval);
    await user.type(interval, '0');

    expect(save()).toBeDisabled();
  });
});

describe('ConnectorEditModal for a setting typed back after the setup (setup.outputs)', () => {
  const VALID_ID = '0f8fad5b-d9cb-469f-a165-70867728950e';
  const base = feedConnector().declaration;
  // A made-up declaration: the feed type with one more setting, declared required.
  const declaration = (
    over: Partial<ConnectorDetail['declaration']> = {}
  ): ConnectorDetail['declaration'] => ({
    ...base,
    parameters: [
      ...base.parameters,
      { name: 'returnedId', type: 'text', label: 'Returned ID', required: true },
    ] as ConnectorDetail['declaration']['parameters'],
    configSchema: {
      ...base.configSchema,
      properties: {
        ...(base.configSchema?.properties as Record<string, unknown>),
        returnedId: { type: 'string', pattern: '^[0-9a-f-]{36}$' },
      },
      required: ['integrationId', 'endpoint', 'returnedId'],
    },
    setup: { kind: 'file', path: 'customer/', values: [], secrets: [], outputs: ['returnedId'] },
    ...over,
  });
  const field = () => screen.getByRole('textbox', { name: /^Returned ID/ });

  it('a waiting connector without it can still save, and setting it sends it', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(
      feedConnector({ status: 'awaiting_setup', declaration: declaration() })
    );

    expect(field()).toBeEnabled();
    expect(save()).toBeEnabled();
    await user.click(field());
    await user.paste(VALID_ID);
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config).toEqual({ pollSeconds: 60, returnedId: VALID_ID });
  });

  it('corrects a wrong value on an active connector', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(
      feedConnector({
        declaration: declaration(),
        config: {
          integrationId: 'int-feed',
          endpoint: FEED_ENDPOINT,
          pollSeconds: 60,
          returnedId: '11111111-1111-1111-1111-111111111111',
        },
      })
    );

    expect(field()).toBeEnabled();
    await user.clear(field());
    await user.paste(VALID_ID);
    await user.click(save());

    expect(onSave.mock.calls[0]![0].config).toMatchObject({ returnedId: VALID_ID });
  });

  it('stays read-only and unsent when the declaration fixes it', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(
      feedConnector({
        declaration: declaration({
          immutableParameters: [...base.immutableParameters, 'returnedId'],
        }),
        config: {
          integrationId: 'int-feed',
          endpoint: FEED_ENDPOINT,
          pollSeconds: 60,
          returnedId: VALID_ID,
        },
      })
    );

    expect(field()).toBeDisabled();
    await user.click(save());
    expect(onSave.mock.calls[0]![0].config).not.toHaveProperty('returnedId');
  });

  it('a required setting that is not an output still blocks the save while empty', () => {
    renderModal(
      feedConnector({ status: 'awaiting_setup', declaration: declaration({ setup: null }) })
    );

    expect(field()).toBeEnabled();
    expect(save()).toBeDisabled();
  });
});

describe('ConnectorEditModal for a TAMS connector with derived-asset sources', () => {
  const pickers = () =>
    screen.getAllByTestId('integration-picker').map((picker) => picker.dataset.label);

  it('asks for the write integration only once creating derived asset sources is on', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(tamsDerivedConnector());

    const toggle = screen.getByRole('checkbox', { name: 'Create TAMS sources for derived assets' });
    expect(toggle).toBeEnabled();
    expect(toggle).not.toBeChecked();
    expect(pickers()).toHaveLength(1);

    await user.click(toggle);

    expect(pickers()).toEqual([expect.any(String), 'Write integration']);
    // The write integration is editable; the store stays fixed.
    expect(pickerProps.current).toMatchObject({ label: 'Write integration', isDisabled: false });
    await user.click(save());
    expect(onSave.mock.calls[0]![0].config).toMatchObject({ createDerivedAssetSources: true });
  });

  it('shows the write integration of a connector that has it on', () => {
    renderModal(
      tamsDerivedConnector({
        config: {
          integrationId: 'int-tams',
          completeAfterSeconds: 3600,
          createDerivedAssetSources: true,
          writeIntegrationId: 'int-write',
        },
      })
    );

    expect(
      screen.getByRole('checkbox', { name: 'Create TAMS sources for derived assets' })
    ).toBeChecked();
    expect(pickerProps.current).toMatchObject({ label: 'Write integration', value: 'int-write' });
  });

  it("shows a refused write integration beside its field, in the reason's words", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn().mockRejectedValue(
      new ApiError({
        status: 400,
        error: {
          code: 'WRITE_INTEGRATION_INVALID',
          message: 'The write integration must be a different integration from integrationId',
          correlationId: 'c',
          timestamp: 't',
          details: [
            {
              field: 'writeIntegrationId',
              reason: 'SAME_INTEGRATION',
              message: 'The write integration must be a different integration from integrationId',
            },
          ] as unknown as Record<string, unknown>,
        },
      })
    );
    const onClose = vi.fn();
    renderModal(
      tamsDerivedConnector({
        config: {
          integrationId: 'int-tams',
          completeAfterSeconds: 3600,
          createDerivedAssetSources: true,
          writeIntegrationId: 'int-tams',
        },
      }),
      { onSave, onClose }
    );

    await user.click(save());

    expect(
      await screen.findByText(
        'Choose a different integration from the one the connector reads with'
      )
    ).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('ConnectorEditModal for a version that declares nothing', () => {
  it('edits the name and description only, and keeps the settings', async () => {
    const user = userEvent.setup();
    const detail = s3Connector({
      declaration: {
        declared: false,
        parameters: [],
        sourceParameters: [],
        capabilities: [],
        immutableParameters: [],
        configSchema: null,
        sourceConfigSchema: null,
        defaults: {},
        sourceDefaults: {},
      },
    });
    const { onSave } = renderModal(detail);

    expect(screen.getByTestId('connector-edit-undeclared')).toBeInTheDocument();
    await user.clear(screen.getByTestId('connector-name-input'));
    await user.type(screen.getByTestId('connector-name-input'), 'Renamed');
    await user.click(save());

    const updates = onSave.mock.calls[0]![0];
    expect(updates).toMatchObject({
      name: 'Renamed',
      description: 'Main production media bucket',
    });
    // The settings are kept: nothing is sent for them. (The S3 platform policy,
    // version retention, history import and tiering, is sent beside them.)
    expect(updates).not.toHaveProperty('config');
  });

  it('saves version retention and history import, and shows the policy in force', async () => {
    const user = userEvent.setup();
    const { onSave } = renderModal(
      s3Connector({
        versionRetention: { mode: 'fixed', maxVersions: 4 },
        effectiveVersionRetention: { mode: 'fixed', maxVersions: 4, source: 'connector' },
      })
    );

    expect(screen.getByTestId('version-retention-count').textContent).toContain('4');
    expect(screen.getByTestId('version-retention-reason')).toBeInTheDocument();
    const max = screen.getByTestId('connector-retention-max');
    await user.clear(max);
    await user.type(max, '7');
    await user.click(screen.getByTestId('connector-import-history'));
    await user.click(save());

    const updates = onSave.mock.calls[0]![0];
    expect(updates.versionRetention).toEqual({ mode: 'fixed', maxVersions: 7 });
    // A top-level field since connector settings became a declared `config` patch.
    expect(updates.importHistory).toBe(true);
  });
});
