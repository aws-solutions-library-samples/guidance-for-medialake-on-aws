/**
 * Card family matrices — 6 families × orientation × size.
 */

import type { Meta, StoryObj } from '@storybook/react';
import { HeartIcon, FolderPlusIcon, ExternalLinkIcon } from 'lucide-react';
import { CardConfigProvider } from '../context/CardConfigContext';
import { AssetCard } from './AssetCard';
import { CompactAssetCard } from './CompactAssetCard';
import { CollectionCard } from './CollectionCard';
import { CompactCollectionCard } from './CompactCollectionCard';
import { EntityCard } from './EntityCard';
import { CompactEntityCard } from './CompactEntityCard';
import type { AssetCardData, CollectionCardData, CardAction, CardSize } from '../types';
import type { EntityCardData } from './entity-types';

const meta: Meta = {
  title: 'Cards/Families',
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj;

const SIZES: CardSize[] = ['small', 'medium', 'large'];
const noop = () => {};

const asset: AssetCardData = {
  id: 'a-1',
  filename: 'summer-vacation-2024.mp4',
  fileType: 'Video',
  fileSize: '12.4 MB',
  dateCreated: 'Jan 15, 2025',
  dateModified: 'Jun 20, 2025',
  type: 'video',
  duration: '02:31',
  thumbnail: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=400&h=300&fit=crop',
  tags: ['hero', 'summer'],
  status: 'processing',
  progress: 62,
};

const actions: CardAction[] = [
  {
    id: 'open',
    labelKey: 'CARD_ACTIONS.OPEN',
    icon: ExternalLinkIcon,
    placement: 'inline',
    onAction: noop,
  },
  {
    id: 'favorite',
    labelKey: 'CARD_ACTIONS.FAVORITE',
    icon: HeartIcon,
    placement: 'inline',
    onAction: noop,
  },
  {
    id: 'addToCollection',
    labelKey: 'CARD_ACTIONS.ADD_TO_COLLECTION',
    icon: FolderPlusIcon,
    placement: 'overflow',
    onAction: noop,
  },
];

const collection: CollectionCardData = {
  id: 'c-1',
  name: 'Travel Photos',
  description: 'Photos from around the world',
  coverImage: 'https://images.unsplash.com/photo-1488646953014-85cb44e25828?w=400',
  assetCount: 45,
  totalAssetCount: 45,
  subCollectionCount: 3,
  isShared: true,
  shareScope: 'team',
  isFavorite: true,
  owner: { id: 'u-1', name: 'Alice' },
  createdAt: '2025-01-01',
  updatedAt: 'Jun 15, 2025',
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
  displayFields: [
    { key: 'role', label: 'Role', value: 'Engineer', fieldType: 'text' },
    { key: 'active', label: 'Active', value: true, fieldType: 'boolean' },
  ],
};

function SizeRow({
  size,
  orientation,
  children,
  width,
}: {
  size: CardSize;
  orientation: 'vertical' | 'horizontal';
  children: React.ReactNode;
  width: string;
}) {
  return (
    <div className={width}>
      <p className="mb-1 text-xs text-text-secondary">
        {size} / {orientation}
      </p>
      <CardConfigProvider
        screenContext="assets"
        sizeMode="fixed"
        orientation={orientation}
        fixedConfig={{ size }}
      >
        {children}
      </CardConfigProvider>
    </div>
  );
}

export const AssetCardMatrix: Story = {
  render: () => (
    <div className="flex flex-col gap-6">
      <div className="flex items-start gap-6">
        {SIZES.map((size) => (
          <SizeRow key={size} size={size} orientation="vertical" width="w-64">
            <AssetCard data={asset} getActions={() => actions} selectable />
          </SizeRow>
        ))}
      </div>
      <div className="flex flex-col gap-4">
        {SIZES.map((size) => (
          <SizeRow key={size} size={size} orientation="horizontal" width="w-[480px]">
            <AssetCard data={asset} getActions={() => actions} />
          </SizeRow>
        ))}
      </div>
    </div>
  ),
};

export const CompactAssetCardMatrix: Story = {
  render: () => (
    <div className="flex items-start gap-6">
      {(['full', 'minimal'] as const).map((mode) => (
        <div key={mode} className="w-56">
          <p className="mb-1 text-xs text-text-secondary">{`interactionMode: ${mode}`}</p>
          <CardConfigProvider
            screenContext="dashboard-widget"
            sizeMode="fixed"
            fixedConfig={{ size: 'small', interactionMode: mode }}
          >
            <CompactAssetCard data={asset} getActions={() => actions} />
          </CardConfigProvider>
        </div>
      ))}
    </div>
  ),
};

export const CollectionCardMatrix: Story = {
  render: () => (
    <div className="flex items-start gap-6">
      {SIZES.map((size) => (
        <div key={size} className="w-64">
          <p className="mb-1 text-xs text-text-secondary">{size}</p>
          <CardConfigProvider screenContext="collections" sizeMode="fixed" fixedConfig={{ size }}>
            <CollectionCard data={collection} />
          </CardConfigProvider>
        </div>
      ))}
      <div className="w-64">
        <p className="mb-1 text-xs text-text-secondary">{'empty'}</p>
        <CardConfigProvider screenContext="collections" sizeMode="fixed">
          <CollectionCard data={{ ...collection, assetCount: 0, coverImage: undefined }} />
        </CardConfigProvider>
      </div>
    </div>
  ),
};

export const CompactCollectionCardStory: Story = {
  name: 'CompactCollectionCard',
  render: () => (
    <div className="w-56">
      <CardConfigProvider screenContext="dashboard-widget" sizeMode="fixed">
        <CompactCollectionCard data={collection} />
      </CardConfigProvider>
    </div>
  ),
};

export const EntityCardMatrix: Story = {
  render: () => (
    <div className="flex flex-col gap-4">
      {SIZES.map((size) => (
        <div key={size} className="w-[480px]">
          <p className="mb-1 text-xs text-text-secondary">{`${size} / horizontal (entity context)`}</p>
          <CardConfigProvider screenContext="entity" sizeMode="fixed" fixedConfig={{ size }}>
            <EntityCard data={entity} />
          </CardConfigProvider>
        </div>
      ))}
      <div className="w-64">
        <p className="mb-1 text-xs text-text-secondary">{'medium / vertical override'}</p>
        <CardConfigProvider screenContext="entity" sizeMode="fixed" orientation="vertical">
          <EntityCard data={entity} />
        </CardConfigProvider>
      </div>
    </div>
  ),
};

export const CompactEntityCardStory: Story = {
  name: 'CompactEntityCard',
  render: () => (
    <div className="w-56">
      <CardConfigProvider screenContext="dashboard-widget" sizeMode="fixed">
        <CompactEntityCard data={entity} />
      </CardConfigProvider>
    </div>
  ),
};
