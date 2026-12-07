/**
 * useAssetCardActions — a SEGMENT card's "add to bin" adds the asset-segment ref (with its
 * lane provenance and the owning asset's display), never a synthesised owning-asset item.
 * This wires the `useSegmentTargets().bin` seam.
 */
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { act, render, renderHook } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const m = vi.hoisted(() => ({ addItem: vi.fn(), dialogItems: null as unknown }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ tenantId: 't-1' }) }));
vi.mock('@/shared/toast', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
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
vi.mock('@/features/asset-bin', () => ({ useAssetBinActions: () => ({ addItem: m.addItem }) }));
vi.mock('../AddToCollectionDialog', () => ({
  AddToCollectionDialog: ({ isOpen, items }: { isOpen: boolean; items: unknown }) => {
    m.dialogItems = isOpen ? items : null;
    return isOpen ? <div>CARD_ACTIONS.ADD_TO_COLLECTION_TITLE</div> : null;
  },
}));
vi.mock('@/shared/api', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api');
  return { ...actual, api: { delete: vi.fn(), post: vi.fn(), get: vi.fn() } };
});

import { AbilityContext, createAbilityFor } from '@/authorization';
import { useAssetCardActions } from '../useAssetCardActions';
import type { SegmentCardData } from '../../types';

const segment: SegmentCardData = {
  id: 'doc-1',
  assetId: 'asset-1',
  assetTitle: 'Interview A',
  assetType: 'video',
  text: 'hello',
  startMs: 1500,
  endMs: 4000,
  namespace: 'audio.speaker-turns',
  sourceRowId: 'row-9',
  sourceVersion: 3,
};

function setup() {
  const ability = createAbilityFor({ userId: 'u-1', tenantId: 't-1', email: 'u@x', scopes: [] });
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
  return renderHook(() => useAssetCardActions('search', []), { wrapper });
}

describe('useAssetCardActions — segment targets (bin, collection)', () => {
  it('offers addToBin on a segment card and adds the asset-segment ref with provenance', () => {
    const { result } = setup();
    const actions = result.current.getSegmentActions(segment);
    const addToBin = actions.find((a) => a.id === 'addToBin');
    expect(addToBin).toBeDefined();

    addToBin!.onAction(segment);

    expect(m.addItem).toHaveBeenCalledTimes(1);
    expect(m.addItem).toHaveBeenCalledWith({
      ref: {
        kind: 'asset_segment',
        assetId: 'asset-1',
        extent: {
          kind: 'time_range',
          timeRange: {
            start_time: { value: 1500, rate: 1000 },
            duration: { value: 2500, rate: 1000 },
          },
        },
      },
      provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'row-9' }],
      display: { name: 'Interview A', type: 'video', lane: 'audio.speaker-turns' },
    });
  });

  it('offers addToCollection on a segment card and opens the dialog on the segment ref', () => {
    const { result } = setup();
    const actions = result.current.getSegmentActions(segment);
    const addToCollection = actions.find((a) => a.id === 'addToCollection');
    expect(addToCollection).toBeDefined();

    act(() => addToCollection!.onAction(segment));

    // The dialog is hosted by the hook; its `items` prop is the segment ref with provenance.
    const dialogs = render(<>{result.current.dialogs}</>);
    expect(dialogs.container.textContent).toContain('CARD_ACTIONS.ADD_TO_COLLECTION_TITLE');
    expect(m.dialogItems).toEqual([
      {
        ref: {
          kind: 'asset_segment',
          assetId: 'asset-1',
          extent: {
            kind: 'time_range',
            timeRange: {
              start_time: { value: 1500, rate: 1000 },
              duration: { value: 2500, rate: 1000 },
            },
          },
        },
        provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'row-9' }],
      },
    ]);
  });
});
