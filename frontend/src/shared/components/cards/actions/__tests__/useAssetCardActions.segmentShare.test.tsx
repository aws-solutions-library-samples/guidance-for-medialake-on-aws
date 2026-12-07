/**
 * useAssetCardActions — a SEGMENT card's "share" creates a share link whose subject is the
 * asset-segment ref and copies the segment's deep link, never the
 * whole asset's.
 */
import type { ReactNode } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const m = vi.hoisted(() => ({
  addItem: vi.fn(),
  dialogItems: null as unknown,
  post: vi.fn(async () => ({ data: { linkId: 'l-1' } })),
}));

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
  return {
    ...actual,
    api: { delete: vi.fn(), post: m.post, get: vi.fn() },
  };
});

import { AbilityContext, createAbilityFor } from '@/authorization';
import { refKey } from '@/shared/types/ref';
import { segmentDeepLink, useAssetCardActions } from '../useAssetCardActions';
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

const REF = {
  kind: 'asset_segment' as const,
  assetId: 'asset-1',
  extent: {
    kind: 'time_range' as const,
    timeRange: {
      start_time: { value: 1500, rate: 1000 },
      duration: { value: 2500, rate: 1000 },
    },
  },
};

describe('useAssetCardActions — segment share', () => {
  it('builds the deep link from the extent and the lane hint', () => {
    expect(
      segmentDeepLink(
        {
          ref: REF,
          refKey: refKey(REF),
          provenance: [{ namespace: 'audio.speaker-turns', version: 3, rowId: 'r' }],
        },
        'https://ml.example'
      )
    ).toBe('https://ml.example/assets/asset-1?seg=t%3A1.5-4&lane=audio.speaker-turns');
    expect(
      segmentDeepLink({ ref: REF, refKey: refKey(REF), provenance: [] }, 'https://ml.example')
    ).toBe('https://ml.example/assets/asset-1?seg=t%3A1.5-4');
  });

  it('creates a link on the segment subject and copies the segment deep link', async () => {
    const writeText = vi.fn(async () => undefined);
    Object.assign(navigator, { clipboard: { writeText } });
    const { result } = setup();
    const share = result.current.getSegmentActions(segment).find((a) => a.id === 'share');
    expect(share).toBeDefined();

    share!.onAction(segment);

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    expect(m.post).toHaveBeenCalledWith('assets/asset-1/share-links', { subject: REF });
    expect(writeText).toHaveBeenCalledWith(
      `${window.location.origin}/assets/asset-1?seg=t%3A1.5-4&lane=audio.speaker-turns`
    );
  });
});
