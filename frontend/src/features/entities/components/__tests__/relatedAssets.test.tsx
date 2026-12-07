/**
 * The related-assets row — the SHARED asset card on an entity page.
 *
 * What is worth pinning here is the wiring, not the card: `CompactAssetCard` has
 * its own suite (`shared/components/cards/families/__tests__/families.test.tsx`),
 * including the selection-ring gate this row depends on. So these tests assert
 * that the row hands the shared card the right data, that relationship context
 * travels through the `caption` slot, that a card is NOT a second tab stop, and
 * — the expensive one — that an unarmed row mounts no media element and resolves
 * no playback URL.
 *
 * The last one is the property the MP4 lifecycle spec exists for ("Omakase
 * players in asset grids: 0"), and an entity page with eight related clips is
 * exactly the shape that used to cost gigabytes.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseAsset = vi.fn();
const mockUseAssetPlayback = vi.fn();
const mockNavigate = vi.fn();

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: (id: string) => mockUseAsset(id),
}));

// Reached only through MediaRenderer, and only once a card is armed.
vi.mock('@/features/asset-detail/api/playback', () => ({
  // The renderer takes the whole resolution now, so it can pass the recorded `format`
  // to the player instead of leaving the library to probe for it.
  useAssetPlayback: (id: string | undefined) => mockUseAssetPlayback(id),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => mockNavigate,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

import { RelatedAssetsSection } from '../RelatedAssetsSection';
import type { RelatedAssetRelationship } from '../related-asset-model';

const ASSET_ID = 'asset-1';

function edge(overrides: Partial<RelatedAssetRelationship> = {}): RelatedAssetRelationship {
  return {
    relationshipId: 'rel-1',
    assetId: ASSET_ID,
    label: 'Shot For',
    canUnlink: false,
    ...overrides,
  };
}

function renderRow(relationships = [edge()]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <RelatedAssetsSection
        relationships={relationships}
        isUnlinkPending={false}
        onUnlink={vi.fn()}
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  mockUseAsset.mockReturnValue({
    data: {
      assetId: ASSET_ID,
      name: 'AD_0100_ice_shelf_reveal.mp4',
      type: 'video',
      mimeType: 'video/mp4',
      size: 963482,
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-02T00:00:00Z',
      status: 'active',
      thumbnailUrl: '/media/thumb/a.jpg',
      representations: [],
      tags: [],
    },
  });
  mockUseAssetPlayback.mockReturnValue({
    data: { url: 'https://media.example/a.mp4', format: 'mp4', representationId: 'rep-1' },
    isError: false,
  });
});

describe('RelatedAssetsSection', () => {
  it('renders nothing when the entity has no asset edges', () => {
    renderRow([]);
    expect(screen.queryByTestId('related-assets-section')).not.toBeInTheDocument();
  });

  it('renders the SHARED asset card, not a local one', () => {
    renderRow();
    // The shared family's own handle. A bespoke tile would not answer to it.
    expect(screen.getByTestId('compact-asset-card')).toBeInTheDocument();
    expect(screen.getByTestId('compact-card-label')).toHaveTextContent(
      'AD_0100_ice_shelf_reveal.mp4'
    );
  });

  it('puts the relationship role in the caption, inside the card', () => {
    renderRow();
    const caption = screen.getByTestId('compact-card-caption');
    expect(caption).toHaveTextContent('Shot For');
    // Inside the card, so it shares the card's hover/focus chrome.
    expect(screen.getByTestId('compact-asset-card')).toContainElement(caption);
  });

  it('shows a timecode only when the edge actually carries one', () => {
    renderRow([edge({ metadata: { timecodeStart: 62_000 } })]);
    expect(screen.getByTestId('compact-card-caption')).toHaveTextContent('01:02');
  });

  it('shows no timecode when nothing on the wire carried one', () => {
    renderRow([edge({ metadata: {} })]);
    expect(screen.getByTestId('compact-card-caption')).not.toHaveTextContent(/\d{2}:\d{2}/);
  });

  it('names the asset by id while the read is in flight', () => {
    mockUseAsset.mockReturnValue({ data: undefined });
    renderRow();
    expect(screen.getByTestId('compact-card-label')).toHaveTextContent(ASSET_ID);
  });

  it('navigates to the asset on press, without nesting a second tab stop', async () => {
    renderRow();
    const card = screen.getByTestId('compact-asset-card');
    // One tab stop per card: the card root itself, never a nested anchor.
    expect(card.querySelectorAll('a')).toHaveLength(0);

    await userEvent.click(card);
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: ASSET_ID },
    });
  });

  /**
   * The edge's own offset opens the asset AT the moment, and shows it.
   *
   * For an interview — one asset, one edge — this is the difference between "watch the
   * programme this is buried in" and "watch this interview". `startTime` is the key the
   * pipeline writes; the older `timecodeStart` reader kept its own contract.
   */
  it('navigates with ?t= and captions the offset when the edge carries startTime', async () => {
    renderRow([edge({ metadata: { startTime: '00:01:12.388', endTime: '00:04:44.947' } })]);
    expect(screen.getByTestId('compact-card-caption')).toHaveTextContent('01:12');

    await userEvent.click(screen.getByTestId('compact-asset-card'));
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: ASSET_ID },
      search: { t: 72.388, te: 284.947 },
    });
  });

  it('omits te when it is not above the start, and sends no search with no start', async () => {
    renderRow([edge({ metadata: { endTime: '00:04:44.947' } })]);
    await userEvent.click(screen.getByTestId('compact-asset-card'));
    expect(mockNavigate).toHaveBeenCalledWith({
      to: '/assets/$assetId',
      params: { assetId: ASSET_ID },
    });
  });

  it('offers no selection control or ring on this surface', () => {
    renderRow();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.getByTestId('compact-asset-card')).not.toHaveAttribute('data-selected');
  });

  it('mounts NO media element and resolves NO playback url before a card is armed', () => {
    renderRow();
    expect(document.querySelectorAll('video, audio')).toHaveLength(0);
    // The resolver lives inside the player, so an unarmed row never calls it.
    expect(mockUseAssetPlayback).not.toHaveBeenCalled();
  });

  it('shows the unlink control only on an edge this end owns', () => {
    renderRow([edge({ canUnlink: false })]);
    expect(screen.queryByText('RELATIONSHIPS.REMOVE')).not.toBeInTheDocument();

    renderRow([edge({ canUnlink: true })]);
    expect(screen.getAllByText('RELATIONSHIPS.REMOVE').length).toBeGreaterThan(0);
  });
});
