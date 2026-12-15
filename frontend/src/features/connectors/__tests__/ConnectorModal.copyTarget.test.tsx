/**
 * The create wizard for a type that copies into another connector's bucket
 * (`copyTarget` in its declaration): the target setting is a pick from the tenant's
 * connectors, the managed intake is the default with a path inside the tenant's shared
 * area, choosing another target moves an untouched path, and the service's refusals by
 * code are shown in words beside the setting they name.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { ApiError } from '@/shared/api';
import { COPYING_ENTRY, TARGET_CONNECTORS } from './copyingFixtures';

const useConnectorCatalogMock = vi.fn();
vi.mock('../api', () => ({
  useConnectorCatalog: () => useConnectorCatalogMock(),
}));

const mockGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

vi.mock('@/features/auth/store/authStore', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/auth/store/authStore')>()),
  useAuthUser: () => ({ tenantId: 'tenant-1' }),
}));

vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: ({ onSelect }: { onSelect: (id: string) => void }) => (
    <button type="button" onClick={() => onSelect('int-account')}>
      select-account
    </button>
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

const next = () => screen.getByRole('button', { name: 'Next' });
const create = () => screen.getByTestId('connector-modal-create-btn');

function renderWizard(onCreate = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ConnectorModal isOpen onClose={vi.fn()} onCreate={onCreate} />
    </QueryClientProvider>
  );
  return { onCreate };
}

const refusal = (code: string, field: string) =>
  new ApiError({
    status: 400,
    error: {
      code,
      message: 'server wording',
      correlationId: 'corr-1',
      timestamp: '2026-12-09T00:00:00Z',
      details: [{ field, message: 'server wording' }] as unknown as Record<string, unknown>,
    },
  });

async function toSettings(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByText('Copier'));
  await user.click(next());
  await user.type(screen.getByTestId('connector-modal-name'), 'Copies');
  await user.click(screen.getByText('select-account'));
}

beforeEach(() => {
  useConnectorCatalogMock.mockReturnValue({ data: [COPYING_ENTRY], isLoading: false });
  mockGet.mockResolvedValue({ data: { items: TARGET_CONNECTORS } });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('a copying type', () => {
  // The wizard's random folder, pinned so the default path is known.
  beforeEach(() => {
    vi.spyOn(crypto, 'getRandomValues').mockImplementation((array: ArrayBufferView) => {
      if (array instanceof Uint8Array) array.set([0xde, 0xad, 0xbe, 0xef].slice(0, array.length));
      return array;
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('defaults to the managed intake with a path in the tenant shared area, and sends them', async () => {
    const user = userEvent.setup();
    const { onCreate } = renderWizard();
    await toSettings(user);

    expect(screen.getByRole('textbox', { name: /^Destination path/ })).toHaveValue(
      'shared/tenant-1/copier/deadbeef/'
    );
    await user.click(next());
    await user.click(create());

    expect(onCreate.mock.calls[0]![0].config).toEqual({
      integrationId: 'int-account',
      destinationConnectorId: 'conn-intake',
      destinationPrefix: 'shared/tenant-1/copier/deadbeef/',
    });
  }, 20_000);

  it('offers only connectors a copy can go into', async () => {
    const user = userEvent.setup();
    renderWizard();
    await toSettings(user);

    await user.click(screen.getByRole('button', { name: /Destination connector/ }));
    expect(await screen.findByRole('option', { name: 'Intake (Media Lake intake)' })).toBeVisible();
    expect(screen.getByRole('option', { name: 'Archive' })).toBeVisible();
    // A role in another account, and a connector of another type, cannot receive copies.
    expect(screen.queryByRole('option', { name: 'Cross account' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'A feed' })).not.toBeInTheDocument();
  }, 20_000);

  it("moves an untouched path to the chosen target's watched prefix", async () => {
    const user = userEvent.setup();
    renderWizard();
    await toSettings(user);

    await user.click(screen.getByRole('button', { name: /Destination connector/ }));
    await user.click(await screen.findByRole('option', { name: 'Archive' }));

    expect(await screen.findByRole('textbox', { name: /^Destination path/ })).toHaveValue(
      'media/copier/deadbeef/'
    );
  }, 20_000);

  it('keeps a path the person typed when the target changes', async () => {
    const user = userEvent.setup();
    renderWizard();
    await toSettings(user);

    const path = screen.getByRole('textbox', { name: /^Destination path/ });
    await user.clear(path);
    await user.type(path, 'mine/');
    await user.click(screen.getByRole('button', { name: /Destination connector/ }));
    await user.click(await screen.findByRole('option', { name: 'Archive' }));

    expect(screen.getByRole('textbox', { name: /^Destination path/ })).toHaveValue('mine/');
  }, 20_000);

  it.each([
    [
      'COPY_TARGET_OUTSIDE_SCOPE',
      'destinationPrefix',
      /inside the prefix the target connector watches/,
    ],
    ['TARGET_BUCKET_NOT_VERSIONED', 'destinationConnectorId', /must have versioning turned on/],
    ['COPY_TARGET_OVERLAP', 'destinationPrefix', /overlapping path/],
  ])(
    'shows %s in words beside %s',
    async (code, field, words) => {
      const user = userEvent.setup();
      const onCreate = vi.fn().mockRejectedValue(refusal(code, field));
      renderWizard(onCreate);
      await toSettings(user);
      await user.click(next());
      await user.click(create());

      // Back on the settings, where the setting can be fixed, in the user's language.
      expect(await screen.findByText(words)).toBeInTheDocument();
      expect(screen.getByTestId('connector-modal-settings')).toBeInTheDocument();
      expect(screen.queryByText('server wording')).not.toBeInTheDocument();
    },
    20_000
  );

  it('says why webhook mode is refused, beside the integration, from the check reason', async () => {
    const user = userEvent.setup();
    const onCreate = vi.fn().mockRejectedValue(
      new ApiError({
        status: 400,
        error: {
          code: 'WEBHOOK_INTEGRATION_INVALID',
          message: 'server wording',
          correlationId: 'corr-1',
          timestamp: '2026-12-09T00:00:00Z',
          details: [
            {
              field: 'integrationId',
              reason: 'WEBHOOK_KEY_MISSING',
              message: 'server wording',
            },
          ] as unknown as Record<string, unknown>,
        },
      })
    );
    renderWizard(onCreate);
    await toSettings(user);
    await user.click(next());
    await user.click(create());

    expect(await screen.findByText(/holds no webhook signing key/)).toBeInTheDocument();
    expect(screen.getByTestId('connector-modal-settings')).toBeInTheDocument();
    expect(screen.queryByText('server wording')).not.toBeInTheDocument();
  }, 20_000);
});
