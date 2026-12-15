/**
 * A source's settings, as the connector type declares them (`sourceParameters`): shown
 * on each watched source's row, changed through the settings dialog (PUT with `config`
 * only), and chosen before a watch when the type declares any (PUT with label + config).
 * A type declaring none keeps the one-step watch and shows no settings.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import type { ConnectorSource } from '../../../types';
import type { SourceDeclaration } from '../sourceDeclaration';

const get = vi.fn();
const put = vi.fn();
const del = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      put: (...args: unknown[]) => put(...args),
      delete: (...args: unknown[]) => del(...args),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, ...rest }: { children: ReactNode }) => <a {...rest}>{children}</a>,
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: vi.fn(), error: vi.fn() } };
});

vi.mock('@/config/awsConfig', async (importOriginal) => ({
  ...(await importOriginal<Record<string, unknown>>()),
  getUiDebounceMs: () => 50,
}));

import { ConnectorSourcesSection } from '../ConnectorSourcesSection';

const WATCHED_REF = '0b6b3d2e-0000-4000-8000-00000000000a';
const NEW_REF = '0b6b3d2e-0000-4000-8000-00000000000d';

/** What a live-source type declares about each source, in the platform's field language. */
const DECLARATION: SourceDeclaration = {
  sourceParameters: [
    {
      name: 'derivationMethod',
      type: 'select',
      label: 'Divide into assets',
      required: false,
      options: [
        { value: 'none', label: 'Do not divide' },
        { value: 'interval', label: 'Every fixed interval' },
      ],
    },
    {
      name: 'derivationEverySeconds',
      type: 'number',
      label: 'Interval (seconds)',
      required: false,
      integer: true,
      min: 60,
      max: 86400,
    },
  ],
  sourceConfigSchema: {
    type: 'object',
    properties: {
      derivationMethod: { type: 'string', enum: ['none', 'interval'] },
      derivationEverySeconds: { type: 'integer', minimum: 60, maximum: 86400 },
    },
    additionalProperties: false,
  },
  sourceDefaults: { derivationMethod: 'none', derivationEverySeconds: 3600 },
};

const NONE_DECLARED: SourceDeclaration = {
  sourceParameters: [],
  sourceConfigSchema: { type: 'object', properties: {}, additionalProperties: false },
  sourceDefaults: {},
};

const WATCHED: ConnectorSource[] = [
  {
    sourceRef: WATCHED_REF,
    label: 'Studio A',
    status: 'watching',
    assetId: 'asset-live',
    liveness: 'live',
    head: '1761203600000000000',
    observedAt: '2026-10-23T10:00:00Z',
    error: null,
    config: { derivationMethod: 'interval', derivationEverySeconds: 600 },
  },
];

function routeGet(url: string) {
  if (url === 'connectors/conn-1/sources') {
    return Promise.resolve({ data: { items: WATCHED } });
  }
  if (url.startsWith('connectors/conn-1/sources/available')) {
    return Promise.resolve({
      data: { items: [{ sourceRef: NEW_REF, label: 'Studio B' }], nextCursor: null },
    });
  }
  return Promise.reject(new Error(`unexpected GET ${url}`));
}

function renderSection(declaration: SourceDeclaration | null, connectorType?: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorSourcesSection
        connectorId="conn-1"
        declaration={declaration}
        connectorType={connectorType}
      />
    </QueryClientProvider>
  );
}

const rowFor = (ref: string) =>
  document.querySelector(
    `[data-testid="connector-source-row"][data-source-ref="${ref}"]`
  ) as HTMLElement | null;

beforeEach(() => {
  get.mockImplementation(routeGet);
  put.mockResolvedValue({ data: { sourceRef: NEW_REF, label: 'Studio B', status: 'watching' } });
});

afterEach(() => {
  cleanup();
  get.mockReset();
  put.mockReset();
  del.mockReset();
});

describe('a watched source with declared settings', () => {
  it('shows its settings on the row and saves a change with config only', async () => {
    const user = userEvent.setup();
    renderSection(DECLARATION);
    const row = await waitFor(() => {
      const r = rowFor(WATCHED_REF);
      expect(r).not.toBeNull();
      return r as HTMLElement;
    });
    const summary = within(row).getByTestId('connector-source-settings');
    expect(summary).toHaveTextContent('Every fixed interval');
    expect(summary).toHaveTextContent('600');

    await user.click(within(row).getByTestId('connector-source-settings-btn'));
    const dialog = await screen.findByRole('dialog');
    const interval = within(dialog).getByRole('spinbutton', { name: /^Interval \(seconds\)/ });
    expect(interval).toHaveValue(600);
    await user.clear(interval);
    await user.type(interval, '1800');
    await user.click(within(dialog).getByTestId('save-source-settings'));

    await waitFor(() =>
      expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${WATCHED_REF}`, {
        config: { derivationMethod: 'interval', derivationEverySeconds: 1800 },
      })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('refuses to save a value outside the declared range', async () => {
    const user = userEvent.setup();
    renderSection(DECLARATION);
    await waitFor(() => expect(rowFor(WATCHED_REF)).not.toBeNull());
    await user.click(within(rowFor(WATCHED_REF)!).getByTestId('connector-source-settings-btn'));
    const dialog = await screen.findByRole('dialog');
    const interval = within(dialog).getByRole('spinbutton', { name: /^Interval \(seconds\)/ });
    await user.clear(interval);
    await user.type(interval, '5');
    expect(within(dialog).getByTestId('save-source-settings')).toBeDisabled();
    expect(put).not.toHaveBeenCalled();
  });
});

describe('watching a source of a type with declared settings', () => {
  it('chooses the settings first, seeded with the defaults, then watches with them', async () => {
    const user = userEvent.setup();
    renderSection(DECLARATION);
    await waitFor(() => expect(rowFor(WATCHED_REF)).not.toBeNull());

    await user.click(screen.getByTestId('add-source-btn'));
    let dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');
    await user.click(
      within(dialog).getByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Studio B"}',
      })
    );
    // Nothing is watched until the settings are confirmed.
    expect(put).not.toHaveBeenCalled();
    dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByTestId('source-settings-form')).toBeInTheDocument();
    expect(within(dialog).getByRole('spinbutton', { name: /^Interval \(seconds\)/ })).toHaveValue(
      3600
    );

    await user.click(within(dialog).getByTestId('watch-with-settings'));
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${NEW_REF}`, {
        label: 'Studio B',
        config: { derivationMethod: 'none', derivationEverySeconds: 3600 },
      })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('goes back to the search without watching', async () => {
    const user = userEvent.setup();
    renderSection(DECLARATION);
    await waitFor(() => expect(rowFor(WATCHED_REF)).not.toBeNull());
    await user.click(screen.getByTestId('add-source-btn'));
    let dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');
    await user.click(
      within(dialog).getByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Studio B"}',
      })
    );
    dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByTestId('source-settings-back'));
    dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByText('Studio B')).toBeInTheDocument();
    expect(put).not.toHaveBeenCalled();
  });
});

describe('a type that declares no source settings', () => {
  it('shows none and watches in one step', async () => {
    const user = userEvent.setup();
    renderSection(NONE_DECLARED);
    await waitFor(() => expect(rowFor(WATCHED_REF)).not.toBeNull());
    expect(screen.queryByTestId('connector-source-settings')).toBeNull();
    expect(screen.queryByTestId('connector-source-settings-btn')).toBeNull();

    await user.click(screen.getByTestId('add-source-btn'));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');
    await user.click(
      within(dialog).getByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Studio B"}',
      })
    );
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith(`connectors/conn-1/sources/${NEW_REF}`, {
        label: 'Studio B',
      })
    );
  });
});

describe('the wording of the settings dialogs follows the connector type', () => {
  const openEdit = async (user: ReturnType<typeof userEvent.setup>, type?: string) => {
    renderSection(DECLARATION, type);
    const row = await waitFor(() => {
      const r = rowFor(WATCHED_REF);
      expect(r).not.toBeNull();
      return r as HTMLElement;
    });
    await user.click(within(row).getByTestId('connector-source-settings-btn'));
    return screen.findByRole('dialog');
  };

  const openAdd = async (user: ReturnType<typeof userEvent.setup>, type?: string) => {
    renderSection(DECLARATION, type);
    await waitFor(() => expect(rowFor(WATCHED_REF)).not.toBeNull());
    await user.click(screen.getByTestId('add-source-btn'));
    let dialog = await screen.findByRole('dialog');
    await within(dialog).findByText('Studio B');
    await user.click(
      within(dialog).getByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Studio B"}',
      })
    );
    dialog = await screen.findByRole('dialog');
    return dialog;
  };

  it('keeps the generic sentences for S3 and TAMS', async () => {
    const user = userEvent.setup();
    const edit = await openEdit(user, 'tams');
    expect(within(edit).getByText('CONNECTORS.SOURCES.SETTINGS_DESC')).toBeInTheDocument();
    cleanup();

    const add = await openAdd(user, 's3');
    expect(
      within(add).getByText('CONNECTORS.SOURCES.SETTINGS_BEFORE_WATCH_DESC')
    ).toBeInTheDocument();
  });

  it('gives Box its own sentences, about copying files', async () => {
    const user = userEvent.setup();
    const edit = await openEdit(user, 'box');
    expect(within(edit).getByText('CONNECTORS.BOX.SOURCES.SETTINGS_DESC')).toBeInTheDocument();
    expect(within(edit).queryByText('CONNECTORS.SOURCES.SETTINGS_DESC')).toBeNull();
    cleanup();

    const add = await openAdd(user, 'box');
    expect(
      within(add).getByText('CONNECTORS.BOX.SOURCES.SETTINGS_BEFORE_WATCH_DESC')
    ).toBeInTheDocument();
    expect(within(add).queryByText('CONNECTORS.SOURCES.SETTINGS_BEFORE_WATCH_DESC')).toBeNull();
  });
});
