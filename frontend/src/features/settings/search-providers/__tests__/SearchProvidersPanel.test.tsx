/**
 * The providers panel: Region gating, the one-per-tenant limit, and what each status
 * lets an operator do.
 *
 * The add button is DISABLED with a reason outside supported Regions and once the
 * tenant has its provider. The backend refuses both regardless; these tests are about
 * the operator never being offered a click that can only fail.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ProviderAvailability, SearchProvider } from '../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${JSON.stringify(vars)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/authorization', () => ({
  RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

const syncMutate = vi.fn();
const deleteMutate = vi.fn();
const createMutate = vi.fn();
let listData: {
  providers: SearchProvider[];
  availability: ProviderAvailability | null;
  maxProvidersPerTenant: number;
};

vi.mock('../api', () => ({
  useSearchProviders: () => ({ data: listData, isLoading: false, error: null }),
  useSyncSearchProvider: () => ({ mutateAsync: syncMutate, isPending: false }),
  useDeleteSearchProvider: () => ({ mutateAsync: deleteMutate, isPending: false }),
  useCreateSearchProvider: () => ({ mutateAsync: createMutate, isPending: false }),
}));

import { SearchProvidersPanel } from '../components/SearchProvidersPanel';

const AVAILABLE: ProviderAvailability = {
  kind: 'bedrock_managed_kb',
  available: true,
  region: 'us-east-1',
  supportedRegions: ['us-east-1', 'eu-west-1'],
  reason: null,
};

function provider(overrides: Partial<SearchProvider> = {}): SearchProvider {
  return {
    providerId: 'sp-1',
    kind: 'bedrock_managed_kb',
    name: 'Marengo KB',
    description: '',
    region: 'us-east-1',
    status: 'ready',
    queryable: true,
    lastError: null,
    settings: {
      audioSegmentation: { method: 'dynamic', durationSec: 4 },
      videoSegmentation: { method: 'dynamic', durationSec: 4 },
      includeImages: true,
      rerank: 'none',
      retrieveDepth: 50,
    },
    resources: {
      knowledgeBaseId: 'KB1',
      knowledgeBaseArn: null,
      knowledgeBaseStatus: 'ACTIVE',
      dataSourceId: 'DS1',
    },
    sync: {
      lastJobId: 'JOB1',
      lastJobStatus: 'COMPLETE',
      startedAt: '2026-09-17T00:00:00Z',
      completedAt: '2026-09-17T00:10:00Z',
      documentsIndexed: 12,
      documentsFailed: 0,
      inProgress: false,
    },
    createdBy: 'u-1',
    createdAt: '2026-09-17T00:00:00Z',
    updatedAt: '2026-09-17T00:10:00Z',
    revision: 3,
    ...overrides,
  };
}

beforeEach(() => {
  syncMutate.mockReset();
  deleteMutate.mockReset();
  createMutate.mockReset();
  listData = { providers: [], availability: AVAILABLE, maxProvidersPerTenant: 1 };
});

describe('Region gating', () => {
  it('offers the add button in a supported Region', () => {
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-add')).not.toBeDisabled();
    expect(screen.getByTestId('providers-empty')).toBeInTheDocument();
  });

  it('disables the add button with the reason outside supported Regions', () => {
    listData.availability = {
      ...AVAILABLE,
      available: false,
      region: 'us-west-2',
      reason: 'not in-Region',
    };
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-add')).toBeDisabled();
    expect(screen.getByText(/UNAVAILABLE_IN_REGION/)).toHaveTextContent('us-west-2');
    expect(screen.getByText(/UNAVAILABLE_IN_REGION/)).toHaveTextContent('us-east-1, eu-west-1');
  });
});

describe('One per tenant', () => {
  it('disables the add button once the tenant has a provider', () => {
    listData.providers = [provider()];
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-add')).toBeDisabled();
    expect(screen.getByText('SEARCH_PROVIDERS.AT_LIMIT')).toBeInTheDocument();
  });

  it('a deleting provider still holds the slot', () => {
    listData.providers = [provider({ status: 'deleting' })];
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-add')).toBeDisabled();
  });
});

describe('Row actions by status', () => {
  it('a ready provider can sync and delete', async () => {
    listData.providers = [provider()];
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-status')).toHaveTextContent(
      'SEARCH_PROVIDERS.STATUS.READY'
    );
    expect(screen.getByTestId('provider-sync')).not.toBeDisabled();
    await userEvent.click(screen.getByTestId('provider-sync'));
    expect(syncMutate).toHaveBeenCalledWith('sp-1');
  });

  it.each(['provisioning', 'initial_sync', 'syncing'] as const)(
    'a %s provider cannot start another sync',
    (status) => {
      listData.providers = [provider({ status, queryable: false })];
      render(<SearchProvidersPanel />);
      expect(screen.getByTestId('provider-sync')).toBeDisabled();
      expect(screen.getByTestId('provider-delete')).not.toBeDisabled();
    }
  );

  it('a deleting provider cannot be deleted again', () => {
    listData.providers = [provider({ status: 'deleting' })];
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-delete')).toBeDisabled();
  });

  it('a failed provider shows the error and can be deleted', () => {
    listData.providers = [
      provider({
        status: 'failed',
        queryable: false,
        lastError: 'create_knowledge_base: AccessDeniedException',
      }),
    ];
    render(<SearchProvidersPanel />);
    expect(screen.getByTestId('provider-error')).toHaveTextContent('AccessDeniedException');
    expect(screen.getByTestId('provider-delete')).not.toBeDisabled();
  });

  it('delete confirms before calling the API', async () => {
    listData.providers = [provider()];
    render(<SearchProvidersPanel />);
    await userEvent.click(screen.getByTestId('provider-delete'));
    expect(deleteMutate).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('provider-delete-confirm-btn'));
    expect(deleteMutate).toHaveBeenCalledWith('sp-1');
  });
});

describe('Adding a provider', () => {
  it('submits the form with defaults and the operator name', async () => {
    render(<SearchProvidersPanel />);
    await userEvent.click(screen.getByTestId('provider-add'));
    await userEvent.type(screen.getByTestId('provider-add-name'), 'Archive KB');
    await userEvent.click(screen.getByTestId('provider-add-submit'));
    expect(createMutate).toHaveBeenCalledWith({
      name: 'Archive KB',
      description: undefined,
      videoSegmentation: { method: 'dynamic', durationSec: 4 },
      audioSegmentation: { method: 'dynamic', durationSec: 4 },
      includeImages: true,
      rerank: 'none',
    });
  });

  it('cannot submit without a name', async () => {
    render(<SearchProvidersPanel />);
    await userEvent.click(screen.getByTestId('provider-add'));
    expect(screen.getByTestId('provider-add-submit')).toBeDisabled();
  });
});
