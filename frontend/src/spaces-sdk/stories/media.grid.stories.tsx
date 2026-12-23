/**
 * Spaces SDK, media: the virtual card grid and its loading skeleton.
 */
import type { Meta, StoryObj } from '@storybook/react';
import {
  AssetCard,
  CardConfigProvider,
  CardGridSkeleton,
  VirtualCardGrid,
} from '@medialake/spaces-sdk/media';
import type { AssetCardData } from '@/shared/components/cards';
import { MODES } from './modes';

const meta: Meta<typeof VirtualCardGrid> = {
  title: 'Spaces SDK/Media/Grid',
  component: VirtualCardGrid,
  subcomponents: { CardGridSkeleton } as never,
  tags: ['autodocs'],
  parameters: { layout: 'fullscreen' },
};
export default meta;
type Story = StoryObj<typeof VirtualCardGrid>;

const items: AssetCardData[] = Array.from({ length: 200 }, (_, i) => ({
  id: `asset-${i}`,
  filename: `clip-${String(i).padStart(3, '0')}.mp4`,
  fileType: 'Video',
  fileSize: `${(i % 90) / 10 + 1} MB`,
  dateCreated: 'Jan 15, 2025',
  dateModified: 'Jun 20, 2025',
  type: 'video',
  tags: i % 3 === 0 ? ['hero'] : [],
}));

function Demo({ loading = false }: { loading?: boolean }) {
  return (
    <div className="h-[28rem] overflow-y-auto p-4">
      <CardConfigProvider screenContext="assets" sizeMode="fixed" fixedConfig={{ size: 'small' }}>
        {loading ? (
          <CardGridSkeleton count={8} />
        ) : (
          <VirtualCardGrid
            items={items}
            aria-label="200 clips"
            renderCard={(item, onPress) => <AssetCard data={item} onPress={onPress} />}
          />
        )}
      </CardConfigProvider>
    </div>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const Loading: Story = { render: () => <Demo loading /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
