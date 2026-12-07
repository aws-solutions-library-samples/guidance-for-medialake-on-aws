/**
 * useAssetCardActions — delete is gated on the CASL `delete` ability, and routed to the
 * single (`POST /assets/{id}/trash`) or bulk (`POST /assets/bulk/trash`) command. Both
 * name the asset revision they act on, read just before sending.
 *
 * Uses the REAL ability builder (permission-set grants + asset restrictions) so the test
 * fails if the subject handed to CASL stops matching the rules — the failure mode where a
 * permitted user sees a greyed-out Delete for every asset.
 */
import type { ReactNode } from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const m = vi.hoisted(() => ({
  del: vi.fn(),
  post: vi.fn(),
  get: vi.fn(),
  user: { tenantId: 't-1' } as { tenantId: string } | null,
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/features/auth', () => ({ useAuthUser: () => m.user }));
vi.mock('@/shared/toast', () => ({ toast: m.toast }));
vi.mock('@/features/me/hooks/useFavoriteStatus', () => ({
  useFavoriteStatus: () => ({
    favoriteIds: new Set(),
    isFavorite: () => false,
    isKnown: () => true,
    isLoading: false,
  }),
}));
vi.mock('@/features/me/api/meHooks', () => ({
  useAddFavorite: () => ({ mutateAsync: vi.fn() }),
  useRemoveFavorite: () => ({ mutateAsync: vi.fn() }),
}));
vi.mock('@/features/asset-bin', () => ({ useAssetBinActions: () => ({ addItem: vi.fn() }) }));
// The resource factory imports `api` from the client module directly, not the barrel.
vi.mock('@/shared/api/apiClient', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api/apiClient');
  return { ...actual, api: { delete: m.del, post: m.post, get: m.get } };
});
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return { ...actual, api: { delete: m.del, post: m.post, get: m.get } };
});

import { AbilityContext, createAbilityFor } from '@/authorization';
import { useAssetCardActions } from '../useAssetCardActions';
import type { AssetCardData } from '../../types';

function card(id: string, status: AssetCardData['status'] = 'active'): AssetCardData {
  return {
    id,
    filename: id,
    fileType: 'Video',
    dateCreated: '',
    dateModified: '',
    type: 'video',
    status,
    tags: [],
  };
}

function setup(scopes: string[]) {
  const ability = createAbilityFor({ userId: 'u-1', tenantId: 't-1', email: 'u@x', scopes });
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
  return renderHook(() => useAssetCardActions('assets', []), { wrapper });
}

function deleteAction(result: ReturnType<typeof setup>['result'], data: AssetCardData) {
  return result.current.getActions(data).find((a) => a.id === 'delete')!;
}

beforeEach(() => {
  vi.clearAllMocks();
  m.user = { tenantId: 't-1' };
  m.del.mockResolvedValue({ data: {} });
  m.get.mockResolvedValue({ data: { rev: 7 } });
  m.post.mockResolvedValue({ data: { deleted: 2, failed: 0, results: [] } });
});

describe('delete gating (CASL)', () => {
  it('is enabled for a user holding assets:delete', () => {
    const { result } = setup(['assets:read', 'assets:delete']);
    expect(deleteAction(result, card('a1')).isDisabled?.(card('a1'))).toBe(false);
    expect(result.current.canDeleteAsset(card('a1'))).toBe(true);
  });

  it('is greyed out — present but disabled — without assets:delete', () => {
    const { result } = setup(['assets:read']);
    const action = deleteAction(result, card('a1'));
    expect(action).toBeDefined();
    expect(action.isDisabled?.(card('a1'))).toBe(true);
  });

  it('is greyed out for an asset the restrictions forbid deleting, even with the grant', () => {
    const { result } = setup(['assets:delete']);
    expect(
      deleteAction(result, card('p', 'processing')).isDisabled?.(card('p', 'processing'))
    ).toBe(true);
    expect(
      deleteAction(result, card('pub', 'published')).isDisabled?.(card('pub', 'published'))
    ).toBe(true);
  });

  it('is disabled when the user has no tenant (cannot match tenant-scoped grants)', () => {
    m.user = null;
    const { result } = setup(['assets:delete']);
    expect(result.current.canDeleteAsset(card('a1'))).toBe(false);
  });

  it('a disabled action does nothing even if invoked', () => {
    const { result } = setup(['assets:read']);
    act(() => void deleteAction(result, card('a1')).onAction(card('a1')));
    expect(m.del).not.toHaveBeenCalled();
  });
});

/** Renders the hook's hosted dialogs, so confirmation goes through the real modal. */
function Harness({ onReady }: { onReady: (api: ReturnType<typeof useAssetCardActions>) => void }) {
  const api = useAssetCardActions('assets', []);
  onReady(api);
  return <>{api.dialogs}</>;
}

function renderHarness(scopes: string[]) {
  const ability = createAbilityFor({ userId: 'u-1', tenantId: 't-1', email: 'u@x', scopes });
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const ref: { current: ReturnType<typeof useAssetCardActions> | null } = { current: null };
  render(
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>
        <Harness onReady={(api) => (ref.current = api)} />
      </AbilityContext.Provider>
    </QueryClientProvider>
  );
  return ref;
}

async function confirmDialog() {
  const dialog = await screen.findByRole('dialog');
  await act(async () => {
    fireEvent.click(within(dialog).getByRole('button', { name: 'ACTIONS.DELETE' }));
  });
}

describe('delete routing', () => {
  it('a single card delete posts the trash command with the current rev', async () => {
    const api = renderHarness(['assets:delete']);
    act(() => {
      const action = api.current!.getActions(card('a1')).find((a) => a.id === 'delete')!;
      void action.onAction(card('a1'));
    });
    await confirmDialog();
    await waitFor(() => expect(m.post).toHaveBeenCalledWith('assets/a1/trash', { expectedRev: 7 }));
    expect(m.get).toHaveBeenCalledWith('assets/a1');
    expect(m.del).not.toHaveBeenCalled();
  });

  it('bulk delete posts only the assets the user may delete, and reports the skip', async () => {
    m.post.mockResolvedValue({
      data: {
        deleted: 1,
        failed: 0,
        notAttempted: 0,
        results: [{ assetId: 'a1', result: 'deleted' }],
      },
    });
    const api = renderHarness(['assets:delete']);
    act(() => api.current!.requestBulkDelete([card('a1'), card('p', 'processing')]));
    await confirmDialog();
    await waitFor(() =>
      expect(m.post).toHaveBeenCalledWith('assets/bulk/trash', {
        items: [{ assetId: 'a1', expectedRev: 7 }],
      })
    );
    await waitFor(() =>
      expect(m.toast.error).toHaveBeenCalledWith(
        expect.stringContaining('CARD_ACTIONS.BULK_DELETE_PARTIAL_REASON')
      )
    );
    expect(m.del).not.toHaveBeenCalled();
  });

  it('bulk delete with nothing deletable sends no request', async () => {
    const api = renderHarness(['assets:read']);
    act(() => api.current!.requestBulkDelete([card('a1'), card('a2')]));
    await confirmDialog();
    expect(m.post).not.toHaveBeenCalled();
  });
});

describe('delete refusal messages (review: say why)', () => {
  it('a refused single delete says why, from the code and blocking status', async () => {
    const { ApiError } = await import('@/shared/api');
    m.post.mockRejectedValue(
      new ApiError({
        status: 409,
        error: {
          code: 'INVALID_STATE',
          message: 'Cannot trash an asset that is purging',
          correlationId: 'c',
          timestamp: 't',
          details: { assetId: 'a1', state: 'purging' },
        },
      })
    );
    const api = renderHarness(['assets:delete']);
    act(() => {
      void api
        .current!.getActions(card('a1'))
        .find((a) => a.id === 'delete')!
        .onAction(card('a1'));
    });
    await confirmDialog();
    await waitFor(() =>
      expect(m.toast.error).toHaveBeenCalledWith(
        'CARD_ACTIONS.DELETE_NOT_DELETABLE:{"status":"CARD_ACTIONS.ASSET_STATUS.PURGING"}'
      )
    );
  });

  it('a stale revision says the asset changed', async () => {
    const { ApiError } = await import('@/shared/api');
    m.post.mockRejectedValue(
      new ApiError({
        status: 409,
        error: {
          code: 'REVISION_CONFLICT',
          message: 'Asset a1 changed since revision 7',
          correlationId: 'c',
          timestamp: 't',
          details: { assetId: 'a1', expectedRev: 7 },
        },
      })
    );
    const api = renderHarness(['assets:delete']);
    act(() => {
      void api
        .current!.getActions(card('a1'))
        .find((a) => a.id === 'delete')!
        .onAction(card('a1'));
    });
    await confirmDialog();
    await waitFor(() =>
      expect(m.toast.error).toHaveBeenCalledWith('CARD_ACTIONS.DELETE_REVISION_CONFLICT')
    );
  });

  it('a partial bulk delete names the most common reason', async () => {
    m.post.mockResolvedValue({
      data: {
        deleted: 1,
        failed: 2,
        notAttempted: 0,
        results: [
          { assetId: 'a1', result: 'deleted' },
          { assetId: 'a2', result: 'rejected', code: 'INVALID_STATE', status: 'purging' },
          { assetId: 'a3', result: 'rejected', code: 'INVALID_STATE', status: 'purging' },
        ],
      },
    });
    const api = renderHarness(['assets:delete']);
    act(() => api.current!.requestBulkDelete([card('a1'), card('a2'), card('a3')]));
    await confirmDialog();
    await waitFor(() => expect(m.toast.error).toHaveBeenCalled());
    const message = m.toast.error.mock.calls[0][0] as string;
    expect(message).toContain('CARD_ACTIONS.BULK_DELETE_PARTIAL_REASON');
    expect(message).toContain('"deleted":1');
    expect(message).toContain('"failed":2');
    expect(message).toContain('DELETE_NOT_DELETABLE');
  });
});
