/**
 * Spaces SDK, media: asset, collection and entity cards, with the card configuration.
 * The data is made up; no API is called.
 */
import type { Meta, StoryObj } from '@storybook/react';
import {
  AssetCard,
  CardConfigProvider,
  CollectionCard,
  CompactAssetCard,
  EntityCard,
} from '@medialake/spaces-sdk/media';
import { makeCardData } from '@/features/collections/__tests__/fixtures';
import type { AssetCardData } from '@/shared/components/cards';
import type { EntityCardData } from '@/shared/components/cards/families/entity-types';
import { MODES } from './modes';

const meta: Meta<typeof AssetCard> = {
  title: 'Spaces SDK/Media/Cards',
  component: AssetCard,
  subcomponents: { CompactAssetCard, CollectionCard, EntityCard, CardConfigProvider } as never,
  tags: ['autodocs'],
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj<typeof AssetCard>;

const asset: AssetCardData = {
  id: 'a-1',
  filename: 'interview-take-2.mp4',
  fileType: 'Video',
  fileSize: '12.4 MB',
  dateCreated: 'Jan 15, 2025',
  dateModified: 'Jun 20, 2025',
  type: 'video',
  duration: '02:31',
  tags: ['interview', 'hero'],
};

const collection = makeCardData({ id: 'c-1', name: 'Travel Photos', description: 'From the trip' });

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

function Demo() {
  return (
    <CardConfigProvider screenContext="assets" sizeMode="fixed" fixedConfig={{ size: 'medium' }}>
      <div className="flex flex-wrap items-start gap-4">
        <div className="w-64">
          <AssetCard data={asset} selectable />
        </div>
        <div className="w-64">
          <CompactAssetCard data={asset} />
        </div>
        <div className="w-64">
          <CollectionCard data={collection} />
        </div>
        <div className="w-64">
          <EntityCard data={entity} />
        </div>
      </div>
    </CardConfigProvider>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
