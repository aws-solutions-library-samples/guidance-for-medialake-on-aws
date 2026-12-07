/**
 * VirtualCardGrid — 1,000-item scroll/perf story.
 *
 * The DOM node count stays bounded (≈ visible rows × columns + overscan)
 * no matter how far you scroll. Open the devtools Elements panel and
 * scroll: rows are recycled, never appended.
 */

import type { Meta, StoryObj } from '@storybook/react';
import { CardConfigProvider } from '../context/CardConfigContext';
import { AssetCard } from '../families/AssetCard';
import { VirtualCardGrid } from './VirtualCardGrid';
import { VirtualCardList } from './VirtualCardList';
import type { AssetCardData } from '../types';

const meta: Meta = {
  title: 'Cards/VirtualCardGrid',
  parameters: { layout: 'fullscreen' },
};
export default meta;
type Story = StoryObj;

const TYPES = ['image', 'video', 'audio', 'document'] as const;
const STATUSES = [undefined, undefined, undefined, 'processing', 'quarantined', 'error'] as const;

function makeItems(count: number): AssetCardData[] {
  return Array.from({ length: count }, (_, i) => ({
    id: `asset-${i}`,
    filename: `asset-${String(i).padStart(4, '0')}.${TYPES[i % TYPES.length] === 'image' ? 'jpg' : 'mp4'}`,
    fileType: TYPES[i % TYPES.length],
    fileSize: `${((i % 90) + 10) / 10} MB`,
    dateCreated: 'Jan 15, 2025',
    dateModified: 'Jun 20, 2025',
    type: TYPES[i % TYPES.length],
    thumbnail: `https://picsum.photos/seed/${i}/400/300`,
    tags: i % 3 === 0 ? ['hero', 'promo'] : [],
    status: STATUSES[i % STATUSES.length],
    progress: STATUSES[i % STATUSES.length] === 'processing' ? (i * 7) % 100 : undefined,
  }));
}

const thousandItems = makeItems(1000);

export const ThousandItems: Story = {
  render: () => (
    <div className="h-screen overflow-y-auto p-4" data-testid="story-scroller">
      <CardConfigProvider screenContext="assets" sizeMode="fixed" fixedConfig={{ size: 'medium' }}>
        <VirtualCardGrid
          items={thousandItems}
          aria-label="1000 assets"
          renderCard={(item, onPress) => <AssetCard data={item} onPress={onPress} selectable />}
        />
      </CardConfigProvider>
    </div>
  ),
};

export const ListView: Story = {
  render: () => (
    <div className="h-screen overflow-y-auto p-4">
      <CardConfigProvider
        screenContext="assets"
        sizeMode="fixed"
        orientation="horizontal"
        fixedConfig={{ size: 'medium' }}
      >
        <VirtualCardList
          items={thousandItems}
          aria-label="1000 assets list"
          renderCard={(item, onPress) => <AssetCard data={item} onPress={onPress} selectable />}
        />
      </CardConfigProvider>
    </div>
  ),
};

export const InfiniteScroll: Story = {
  render: function InfiniteScrollStory() {
    return (
      <div className="h-screen overflow-y-auto p-4">
        <CardConfigProvider screenContext="assets" sizeMode="fixed">
          <VirtualCardGrid
            items={makeItems(60)}
            hasNextPage
            isFetchingNextPage={false}
            onLoadMore={() => {
              // Storybook demo — the loader row + trigger wiring is what's on display.
            }}
            aria-label="infinite assets"
            renderCard={(item, onPress) => <AssetCard data={item} onPress={onPress} />}
          />
        </CardConfigProvider>
      </div>
    );
  },
};
