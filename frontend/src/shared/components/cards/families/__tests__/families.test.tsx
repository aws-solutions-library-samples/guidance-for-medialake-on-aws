/**
 * Family composer tests — the 6 rebuilt families over Card.* primitives.
 *
 * Validates:
 * - AssetCard renders media/metadata/action-bar per CardConfig, vertical
 *   and horizontal, and honors ordered visibleFields
 * - CompactAssetCard suppresses actions in minimal interaction mode
 * - CollectionCard renders cover states (image / placeholder / empty)
 * - EntityCard renders through the entity-headers registry + displayFields
 * - CompactEntityCard falls back to the type gradient without a thumbnail
 * - families require a CardConfigProvider (throw without one)
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, act, renderHook } from '@testing-library/react';
import { HeartIcon } from 'lucide-react';
import { useSelectionActions, type SelectionActions } from '@/stores/selectionStore';
import { CardConfigProvider } from '../../context/CardConfigContext';
import { AssetCard } from '../AssetCard';
import { CompactAssetCard } from '../CompactAssetCard';
import { CollectionCard } from '../CollectionCard';
import { CompactCollectionCard } from '../CompactCollectionCard';
import { EntityCard } from '../EntityCard';
import { CompactEntityCard } from '../CompactEntityCard';
import type { AssetCardData, CollectionCardData, CardAction } from '../../types';
import type { EntityCardData } from '../entity-types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

afterEach(() => cleanup());

const asset: AssetCardData = {
  id: 'a-1',
  filename: 'clip.mp4',
  fileType: 'Video',
  fileSize: '12.4 MB',
  dateCreated: 'Jan 1, 2025',
  dateModified: 'Jan 2, 2025',
  type: 'video',
  duration: '02:31',
  tags: ['hero'],
  status: 'processing',
  progress: 40,
};

const collection: CollectionCardData = {
  id: 'c-1',
  name: 'Travel Photos',
  assetCount: 45,
  totalAssetCount: 45,
  subCollectionCount: 3,
  isShared: true,
  shareScope: 'team',
  isFavorite: true,
  owner: { id: 'u-1', name: 'Alice' },
  createdAt: '2025-01-01',
  updatedAt: '2025-06-15',
};

const entity: EntityCardData = {
  id: 'e-1',
  entityTypeId: 'person',
  entityTypeName: 'Person',
  name: 'Ada Lovelace',
  status: 'active',
  createdAt: '2025-01-01',
  updatedAt: '2025-06-15',
  relationships: [{ type: 'appears_in', label: 'appears in', count: 3 }],
  displayFields: [{ key: 'role', label: 'Role', value: 'Engineer', fieldType: 'text' }],
};

const favoriteAction: CardAction = {
  id: 'favorite',
  labelKey: 'CARD_ACTIONS.FAVORITE',
  icon: HeartIcon,
  placement: 'inline',
  onAction: vi.fn(),
};

function withConfig(
  ui: React.ReactNode,
  props: Partial<React.ComponentProps<typeof CardConfigProvider>> = {}
) {
  return render(
    <CardConfigProvider screenContext="assets" sizeMode="fixed" {...props}>
      {ui}
    </CardConfigProvider>
  );
}

describe('AssetCard', () => {
  it('renders media, status chip, progress bar, metadata and actions', () => {
    withConfig(<AssetCard data={asset} getActions={() => [favoriteAction]} />);

    expect(screen.getByTestId('asset-card')).toBeInTheDocument();
    expect(screen.getByText('STATUS.PROCESSING')).toBeInTheDocument();
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40');
    // Title + a visible field
    expect(screen.getByText('clip.mp4')).toBeInTheDocument();
    expect(screen.getByText('12.4 MB')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'CARD_ACTIONS.FAVORITE' })).toBeInTheDocument();
  });

  it('honors the ordered visibleFields config (fileSize hidden)', () => {
    withConfig(<AssetCard data={asset} />, {
      fixedConfig: { visibleFields: ['filename', 'dateCreated'] },
    });
    expect(screen.queryByText('12.4 MB')).not.toBeInTheDocument();
    expect(screen.getByText('Jan 1, 2025')).toBeInTheDocument();
  });

  it('renders horizontally when the config orientation says so', () => {
    withConfig(<AssetCard data={asset} />, { orientation: 'horizontal' });
    expect(screen.getByTestId('asset-card').className).toContain('flex-row');
  });

  it('hides metadata when showMetadata is off', () => {
    withConfig(<AssetCard data={asset} />, { fixedConfig: { showMetadata: false } });
    expect(screen.queryByText('12.4 MB')).not.toBeInTheDocument();
  });

  it('throws without a CardConfigProvider', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<AssetCard data={asset} />)).toThrow(/CardConfigProvider/);
    spy.mockRestore();
  });
});

describe('CompactAssetCard', () => {
  it('renders label + actions in full interaction mode', () => {
    withConfig(<CompactAssetCard data={asset} getActions={() => [favoriteAction]} />, {
      fixedConfig: { interactionMode: 'full' },
    });
    expect(screen.getByTestId('compact-card-label')).toHaveTextContent('clip.mp4');
    expect(screen.getByRole('button', { name: 'CARD_ACTIONS.FAVORITE' })).toBeInTheDocument();
  });

  it('suppresses actions and selection in minimal interaction mode', () => {
    withConfig(<CompactAssetCard data={asset} getActions={() => [favoriteAction]} selectable />, {
      fixedConfig: { interactionMode: 'minimal' },
    });
    expect(screen.queryByRole('button', { name: 'CARD_ACTIONS.FAVORITE' })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
  });

  it('renders a caller-supplied caption inside the card', () => {
    withConfig(<CompactAssetCard data={asset} caption={<span>Shot For</span>} />);
    expect(screen.getByTestId('compact-card-caption')).toHaveTextContent('Shot For');
  });

  it('renders no caption row when the caller supplies none', () => {
    withConfig(<CompactAssetCard data={asset} />);
    expect(screen.queryByTestId('compact-card-caption')).not.toBeInTheDocument();
  });
});

/**
 * The selection ring follows `selectable` — a card that offers no selection
 * control must not paint selection state.
 *
 * Both families read the GLOBAL `selectionStore`, so an embedded card used to show
 * a ring purely because that asset was selected on the assets page. The dashboard
 * widgets and the entity page's related-assets row are the surfaces that hit it;
 * neither passes `selectable`, and neither has any way for a reader to clear the
 * selection they can see.
 *
 * `data-selected` is the ring's own handle on `CardRoot`, asserted instead of the
 * Tailwind ring classes so a restyle cannot silently pass this.
 */
describe('selection ring is gated on selectable', () => {
  const SELECTED_ID = 'a-1';

  /**
   * Selection is set through the store's PUBLIC actions rather than by poking
   * state: the store is a module singleton that deliberately does not export
   * itself, and driving it the way the assets page drives it is what makes this
   * a test of the real behaviour.
   */
  function selectionActions(): SelectionActions {
    return renderHook(() => useSelectionActions()).result.current;
  }

  beforeEach(() => {
    const actions = selectionActions();
    act(() => actions.add([SELECTED_ID]));
  });

  afterEach(() => {
    const actions = selectionActions();
    act(() => actions.clear());
  });

  it('paints the ring on a selectable AssetCard', () => {
    withConfig(<AssetCard data={asset} selectable />);
    expect(screen.getByTestId('asset-card')).toHaveAttribute('data-selected', 'true');
  });

  it('does NOT paint the ring on an embedded AssetCard', () => {
    withConfig(<AssetCard data={asset} />);
    expect(screen.getByTestId('asset-card')).not.toHaveAttribute('data-selected');
  });

  it('paints the ring on a selectable CompactAssetCard', () => {
    withConfig(<CompactAssetCard data={asset} selectable />, {
      fixedConfig: { interactionMode: 'full' },
    });
    expect(screen.getByTestId('compact-asset-card')).toHaveAttribute('data-selected', 'true');
  });

  it('does NOT paint the ring on an embedded CompactAssetCard', () => {
    withConfig(<CompactAssetCard data={asset} />, {
      fixedConfig: { interactionMode: 'minimal' },
    });
    expect(screen.getByTestId('compact-asset-card')).not.toHaveAttribute('data-selected');
  });
});

describe('CollectionCard', () => {
  it('renders status icons and the asset count', () => {
    withConfig(<CollectionCard data={collection} />, { screenContext: 'collections' });
    expect(screen.getByTestId('favorite-badge')).toBeInTheDocument();
    expect(screen.getByTestId('shared-badge')).toBeInTheDocument();
    expect(screen.getByTestId('asset-count-badge')).toBeInTheDocument();
    expect(screen.getByText('Travel Photos')).toBeInTheDocument();
  });

  it('marks rule-populated collections, which behave differently from curated ones', () => {
    withConfig(<CollectionCard data={{ ...collection, membershipType: 'dynamic' }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('smart-badge')).toBeInTheDocument();
  });

  it('does not mark a hand-curated collection as rule-populated', () => {
    withConfig(<CollectionCard data={{ ...collection, membershipType: 'manual' }} />, {
      screenContext: 'collections',
    });
    expect(screen.queryByTestId('smart-badge')).not.toBeInTheDocument();
  });

  it('invites assets when the collection is empty', () => {
    withConfig(<CollectionCard data={{ ...collection, assetCount: 0, totalAssetCount: 0 }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('collection-cover-empty')).toBeInTheDocument();
  });

  it('shows a cover image in preference to the placeholder', () => {
    withConfig(<CollectionCard data={{ ...collection, coverImage: 'https://x/c.jpg' }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('cover-image')).toBeInTheDocument();
    expect(screen.queryByTestId('cover-placeholder')).not.toBeInTheDocument();
  });

  it('still shows a cover for an empty collection that has one', () => {
    // An empty collection with a deliberately chosen cover should not be
    // overridden by the "add assets" prompt.
    withConfig(
      <CollectionCard
        data={{ ...collection, assetCount: 0, totalAssetCount: 0, coverImage: 'https://x/c.jpg' }}
      />,
      { screenContext: 'collections' }
    );
    expect(screen.getByTestId('cover-image')).toBeInTheDocument();
    expect(screen.queryByTestId('collection-cover-empty')).not.toBeInTheDocument();
  });

  it('tints the placeholder with the accent colour so a wall of folders is scannable', () => {
    withConfig(<CollectionCard data={{ ...collection, color: '#ef4444' }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('cover-placeholder')).toHaveStyle({
      backgroundColor: '#ef444424',
    });
  });

  it('ignores a colour that is not a plain hex rather than emitting broken CSS', () => {
    withConfig(<CollectionCard data={{ ...collection, color: 'rebeccapurple' }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('cover-placeholder')).toBeInTheDocument();
  });

  it('gives the cover a FIXED height, so card size cannot follow column width', () => {
    // This is the whole point of the redesign: an aspect-ratio cover made a card
    // in a wide column render hundreds of pixels tall.
    withConfig(<CollectionCard data={collection} />, { screenContext: 'collections' });
    const media = screen.getByTestId('collection-card').querySelector('[data-slot="card-media"]');
    expect(media?.className).toMatch(/h-\[\d+px\]/);
    expect(media).not.toHaveStyle({ aspectRatio: '3 / 2' });
  });

  it('prefers the subtree rollup over the direct count when one is available', () => {
    withConfig(<CollectionCard data={{ ...collection, assetCount: 45, totalAssetCount: 61 }} />, {
      screenContext: 'collections',
    });
    expect(screen.getByTestId('asset-count-badge')).toHaveTextContent('61');
  });

  it('shows the sub-collection count only when there are sub-collections', () => {
    const { unmount } = withConfig(<CollectionCard data={collection} />, {
      screenContext: 'collections',
    });
    expect(screen.getByText('3')).toBeInTheDocument();
    unmount();

    withConfig(<CollectionCard data={{ ...collection, subCollectionCount: 0 }} />, {
      screenContext: 'collections',
    });
    expect(
      screen.getByTestId('collection-card').querySelector('[data-field="subCollectionCount"]')
    ).toBeNull();
  });
});

describe('CompactCollectionCard', () => {
  it('renders placeholder cover + label', () => {
    withConfig(<CompactCollectionCard data={collection} />, {
      screenContext: 'dashboard-widget',
    });
    expect(screen.getByTestId('compact-collection-cover-placeholder')).toBeInTheDocument();
    expect(screen.getByTestId('compact-collection-label')).toHaveTextContent('Travel Photos');
  });

  it('shares the collection visual language with the full card', () => {
    // These drifted once: the collections page was redesigned and the Home page
    // widgets were left on the old treatment, so from a user's point of view the
    // redesign had not happened.
    withConfig(<CompactCollectionCard data={{ ...collection, color: '#ef4444' }} />, {
      screenContext: 'dashboard-widget',
    });
    expect(screen.getByTestId('compact-collection-cover-placeholder')).toHaveStyle({
      backgroundColor: '#ef444424',
    });
  });

  it('uses a fixed band height so a widget column cannot stretch it', () => {
    withConfig(<CompactCollectionCard data={collection} />, {
      screenContext: 'dashboard-widget',
    });
    const media = screen
      .getByTestId('compact-collection-card')
      .querySelector('[data-slot="card-media"]');
    expect(media?.className).toMatch(/h-\[\d+px\]/);
  });

  it('shows the count as a bare number, not a spelled-out pill', () => {
    withConfig(<CompactCollectionCard data={collection} />, {
      screenContext: 'dashboard-widget',
    });
    expect(screen.getByTestId('compact-collection-asset-count')).toHaveTextContent('45');
  });

  it('hides the count at zero, where the empty band already says it', () => {
    withConfig(
      <CompactCollectionCard data={{ ...collection, assetCount: 0, totalAssetCount: 0 }} />,
      { screenContext: 'dashboard-widget' }
    );
    expect(screen.queryByTestId('compact-collection-asset-count')).not.toBeInTheDocument();
  });

  it('marks shared and rule-populated collections', () => {
    withConfig(<CompactCollectionCard data={{ ...collection, membershipType: 'dynamic' }} />, {
      screenContext: 'dashboard-widget',
    });
    expect(screen.getByTestId('compact-collection-shared-indicator')).toBeInTheDocument();
    expect(screen.getByTestId('compact-collection-smart-indicator')).toBeInTheDocument();
  });

  it('prefers a cover image over the placeholder', () => {
    withConfig(<CompactCollectionCard data={{ ...collection, coverImage: 'https://x/c.jpg' }} />, {
      screenContext: 'dashboard-widget',
    });
    expect(screen.getByTestId('compact-collection-cover-image')).toBeInTheDocument();
  });
});

describe('EntityCard', () => {
  it('renders via the entity-headers registry with displayFields + relationships', () => {
    withConfig(<EntityCard data={entity} />, { screenContext: 'entity' });
    expect(screen.getByTestId('entity-card')).toBeInTheDocument();
    expect(screen.getByTestId('entity-field-role')).toHaveTextContent('Role:');
    expect(screen.getByTestId('relationship-appears_in')).toHaveTextContent('3');
  });

  it('is horizontal in the entity screen context', () => {
    withConfig(<EntityCard data={entity} />, { screenContext: 'entity' });
    expect(screen.getByTestId('entity-card').className).toContain('flex-row');
  });

  it('relationship clicks do not fire the card press', () => {
    const onPress = vi.fn();
    const onRel = vi.fn();
    withConfig(<EntityCard data={entity} onPress={onPress} onRelationshipClick={onRel} />, {
      screenContext: 'entity',
    });
    screen.getByTestId('relationship-appears_in').click();
    expect(onRel).toHaveBeenCalledWith('e-1', 'appears_in');
    expect(onPress).not.toHaveBeenCalled();
  });
});

describe('CompactEntityCard', () => {
  it('falls back to the entity-type gradient without a thumbnail', () => {
    withConfig(<CompactEntityCard data={entity} />, { screenContext: 'dashboard-widget' });
    expect(screen.getByTestId('compact-entity-gradient')).toBeInTheDocument();
    expect(screen.getByTestId('compact-entity-type-badge')).toHaveTextContent('Person');
  });

  it('routes playable primary-asset art through the card media registry', () => {
    // A counterpart whose thumbnail IS its primary video: the media slot is the
    // registry's video renderer (poster + pooled player), not a plain <img>.
    withConfig(
      <CompactEntityCard
        data={{
          ...entity,
          thumbnail: '/media/thumb/t/a-9/320.webp',
          thumbnailAssetType: 'video',
          thumbnailAssetId: 'a-9',
        }}
      />,
      { screenContext: 'entity' }
    );
    expect(screen.getByTestId('compact-entity-playable')).toBeInTheDocument();
    expect(screen.queryByTestId('compact-entity-thumbnail')).not.toBeInTheDocument();
  });

  it('a typed thumbnail WITHOUT an asset id stays a plain image — nothing to resolve', () => {
    withConfig(
      <CompactEntityCard
        data={{ ...entity, thumbnail: '/media/thumb/x.webp', thumbnailAssetType: 'video' }}
      />,
      { screenContext: 'entity' }
    );
    expect(screen.queryByTestId('compact-entity-playable')).not.toBeInTheDocument();
    expect(screen.getByTestId('compact-entity-thumbnail')).toBeInTheDocument();
  });

  it('shows the name label by default (config.showMetadata is true)', () => {
    withConfig(<CompactEntityCard data={entity} />, { screenContext: 'entity' });
    expect(screen.getByTestId('compact-entity-label')).toBeInTheDocument();
  });

  it('hides the name label when the grid config turns metadata off', () => {
    // The entity page "Hide card details" toggle flows here through the section's
    // CardConfigProvider. The type badge stays — identification, not detail.
    withConfig(<CompactEntityCard data={entity} />, {
      screenContext: 'entity',
      fixedConfig: { showMetadata: false },
    });
    expect(screen.queryByTestId('compact-entity-label')).not.toBeInTheDocument();
    expect(screen.getByTestId('compact-entity-type-badge')).toBeInTheDocument();
  });

  it('an explicit showLabel overrides the config', () => {
    withConfig(<CompactEntityCard data={entity} showLabel />, {
      screenContext: 'entity',
      fixedConfig: { showMetadata: false },
    });
    expect(screen.getByTestId('compact-entity-label')).toBeInTheDocument();
  });
});
