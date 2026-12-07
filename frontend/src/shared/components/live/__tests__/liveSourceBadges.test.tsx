/**
 * Live-source assets wear their liveness: the shared badge, the asset card's Live
 * badge (live and stalled only — a complete source plays on demand like any asset),
 * and the transforms that carry `mediaTimeline.liveness` from the reads to the cards.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { LivenessBadge } from '../LivenessBadge';
import { NotInStoreBadge } from '../NotInStoreBadge';
import { isLiveness } from '../liveness';
import { CardConfigProvider } from '@/shared/components/cards/context/CardConfigContext';
import { AssetCard } from '@/shared/components/cards/families/AssetCard';
import type { AssetCardData } from '@/shared/components/cards/types';
import {
  transformApiAsset,
  transformAssetToCardData,
  transformSearchResultToCardData,
  type BackendAssetResponse,
} from '@/features/assets/utils/transformAsset';
import type { AssetSearchItem } from '@/features/search/types';
import { isLiveSourceAsset, sourcePlaybackPhase } from '@/features/asset-detail/utils/liveSource';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));
vi.mock('@/shared/components/cards/media/MediaRenderer', () => ({
  MediaRenderer: () => <div data-testid="media-stub" />,
}));

afterEach(() => cleanup());

const TIMELINE = {
  start: '1761200000000000000',
  head: '1761203600000000000',
  end: null,
  headUpdatedAt: '2026-10-23T10:00:00Z',
  segmentDuration: 6,
  liveness: 'live' as const,
};

describe('LivenessBadge', () => {
  it.each([
    ['live', 'common:MEDIA.LIVENESS.LIVE'],
    ['stalled', 'common:MEDIA.LIVENESS.STALLED'],
  ] as const)('reads %s', (liveness, label) => {
    render(<LivenessBadge liveness={liveness} />);
    const badge = screen.getByTestId('liveness-badge');
    expect(badge).toHaveAttribute('data-liveness', liveness);
    expect(badge).toHaveTextContent(label);
  });

  it('marks nothing for a complete source: every asset is assumed complete', () => {
    render(<LivenessBadge liveness="complete" />);
    expect(screen.queryByTestId('liveness-badge')).toBeNull();
  });

  it('knows the three states and nothing else', () => {
    expect(['live', 'stalled', 'complete'].every(isLiveness)).toBe(true);
    expect(isLiveness('growing')).toBe(false);
    expect(isLiveness(undefined)).toBe(false);
  });
});

describe('NotInStoreBadge', () => {
  it('reads Not in store', () => {
    render(<NotInStoreBadge />);
    expect(screen.getByTestId('not-in-store-badge')).toHaveTextContent(
      'common:LIVE.NOT_IN_STORE_BADGE'
    );
  });
});

describe('the asset card', () => {
  const card = (over: Partial<AssetCardData> = {}): AssetCardData => ({
    id: 'a-1',
    filename: 'Studio A',
    fileType: 'Video',
    dateCreated: 'Oct 23, 2026',
    dateModified: 'Oct 23, 2026',
    type: 'video',
    tags: [],
    ...over,
  });
  const renderCard = (data: AssetCardData) =>
    render(
      <CardConfigProvider screenContext="assets" sizeMode="fixed">
        <AssetCard data={data} />
      </CardConfigProvider>
    );

  it('badges a live source that is live or stalled', () => {
    renderCard(card({ liveness: 'live' }));
    expect(screen.getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'live');
    cleanup();
    renderCard(card({ liveness: 'stalled' }));
    expect(screen.getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'stalled');
  });

  it('badges a source whose media the store has deleted, beside its liveness', () => {
    renderCard(card({ liveness: 'complete', notInStore: true }));
    expect(screen.getByTestId('not-in-store-badge')).toBeInTheDocument();
    expect(screen.queryByTestId('liveness-badge')).toBeNull();
    cleanup();
    renderCard(card({ liveness: 'stalled', notInStore: true }));
    expect(screen.getByTestId('not-in-store-badge')).toBeInTheDocument();
    expect(screen.getByTestId('liveness-badge')).toHaveAttribute('data-liveness', 'stalled');
    cleanup();
    renderCard(card({ liveness: 'live' }));
    expect(screen.queryByTestId('not-in-store-badge')).toBeNull();
  });

  it('does not badge a complete source, nor any other asset', () => {
    renderCard(card({ liveness: 'complete' }));
    expect(screen.queryByTestId('liveness-badge')).toBeNull();
    cleanup();
    renderCard(card());
    expect(screen.queryByTestId('liveness-badge')).toBeNull();
  });
});

describe('the transforms', () => {
  const raw = (over: Partial<BackendAssetResponse> = {}): BackendAssetResponse => ({
    assetId: 'a-1',
    tenantId: 't-1',
    inventoryId: 'inv-1',
    title: 'Studio A',
    assetType: 'video',
    status: 'active',
    version: 1,
    fileSize: null,
    createdAt: '2026-10-23T09:00:00Z',
    updatedAt: '2026-10-23T10:00:00Z',
    createdBy: '',
    ...over,
  });

  it('carries the media timeline and source ref of a live-source asset to the card', () => {
    const asset = transformApiAsset(
      raw({ mediaTimeline: TIMELINE, sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a' })
    );
    expect(asset.mediaTimeline).toEqual(TIMELINE);
    expect(asset.sourceRef).toBe('0b6b3d2e-0000-4000-8000-00000000000a');
    expect(isLiveSourceAsset(asset)).toBe(true);
    expect(transformAssetToCardData(asset).liveness).toBe('live');
  });

  it('marks a complete source with no media left in the store as not in store', () => {
    const gone = transformApiAsset(
      raw({
        mediaTimeline: {
          ...TIMELINE,
          end: TIMELINE.head,
          liveness: 'complete',
          availableFrom: TIMELINE.head,
        },
        sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
      })
    );
    expect(transformAssetToCardData(gone).notInStore).toBe(true);
    const partly = transformApiAsset(
      raw({
        mediaTimeline: { ...TIMELINE, availableFrom: '1761200600000000000' },
        sourceRef: '0b6b3d2e-0000-4000-8000-00000000000a',
      })
    );
    expect('notInStore' in transformAssetToCardData(partly)).toBe(false);
  });

  it('adds nothing to an ordinary asset', () => {
    const asset = transformApiAsset(raw());
    expect('mediaTimeline' in asset).toBe(false);
    expect('sourceRef' in asset).toBe(false);
    expect(isLiveSourceAsset(asset)).toBe(false);
    expect('liveness' in transformAssetToCardData(asset)).toBe(false);
    expect('notInStore' in transformAssetToCardData(asset)).toBe(false);
  });

  it('reads liveness from a search hit when the index projects it', () => {
    const hit = {
      documentKind: 'asset',
      assetId: 'a-1',
      title: 'Studio A',
      assetType: 'video',
      mediaTimeline: { liveness: 'stalled' },
    } as unknown as AssetSearchItem;
    expect(transformSearchResultToCardData(hit).liveness).toBe('stalled');
    const plain = { documentKind: 'asset', assetId: 'a-2' } as unknown as AssetSearchItem;
    expect('liveness' in transformSearchResultToCardData(plain)).toBe(false);
  });

  it('plays the live manifest until the source is complete', () => {
    expect(sourcePlaybackPhase('live')).toBe('live');
    expect(sourcePlaybackPhase('stalled')).toBe('live');
    expect(sourcePlaybackPhase(undefined)).toBe('live');
    expect(sourcePlaybackPhase('complete')).toBe('complete');
  });
});
