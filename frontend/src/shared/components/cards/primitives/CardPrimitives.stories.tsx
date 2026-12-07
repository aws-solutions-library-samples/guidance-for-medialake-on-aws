/**
 * Card primitive state matrices — status chips, progress, metadata,
 * action bar, selection, composed example.
 */

import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { HeartIcon, FolderPlusIcon, ExternalLinkIcon, TrashIcon } from 'lucide-react';
import { CardRoot } from './CardRoot';
import { CardMedia } from './CardMedia';
import { CardMetadata } from './CardMetadata';
import { CardActionBar } from './CardActionBar';
import { CardBadges } from './CardBadges';
import { CardStatusChip } from './CardStatusChip';
import { CardProgressBar } from './CardProgressBar';
import { CardSelectionCheckbox } from './CardSelectionCheckbox';
import { CardOverlay } from './CardOverlay';
import { MediaRenderer } from '../media/MediaRenderer';
import { resolveVisibleFields, DEFAULT_VISIBLE_ASSET_FIELDS } from '../fields/registry';
import type { AssetCardData, CardAction, CardSize } from '../types';
import type { AssetStatus } from '@/features/asset-detail/types/asset.types';

const meta: Meta = {
  title: 'Cards/Primitives',
  parameters: { layout: 'padded' },
};
export default meta;
type Story = StoryObj;

const sampleData: AssetCardData = {
  id: 'a-1',
  filename: 'summer-vacation-2024.mp4',
  fileType: 'Video',
  fileSize: '12.4 MB',
  dateCreated: 'Jan 15, 2025',
  dateModified: 'Jun 20, 2025',
  type: 'video',
  duration: '02:31',
  thumbnail: 'https://images.unsplash.com/photo-1506905925346-21bda4d32df4?w=400&h=300&fit=crop',
  tags: ['hero', 'summer', 'promo', 'extra'],
  description: 'Beautiful summer vacation footage',
  status: 'active',
};

const noop = () => {};

const sampleActions: CardAction[] = [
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
    isActive: () => true,
    onAction: noop,
  },
  {
    id: 'addToCollection',
    labelKey: 'CARD_ACTIONS.ADD_TO_COLLECTION',
    icon: FolderPlusIcon,
    placement: 'inline',
    onAction: noop,
  },
  {
    id: 'delete',
    labelKey: 'CARD_ACTIONS.DELETE',
    icon: TrashIcon,
    placement: 'overflow',
    variant: 'danger',
    onAction: noop,
  },
];

const STATUSES: AssetStatus[] = [
  'active',
  'uploading',
  'processing',
  'in_review',
  'quarantined',
  'error',
  'archived',
  'deleted',
];

export const StatusChipMatrix: Story = {
  render: () => (
    <div className="grid grid-cols-4 gap-4">
      {STATUSES.map((status) => (
        <div key={status} className="relative h-24 rounded-xl bg-surface-bg p-2">
          <CardStatusChip status={status} />
          <span className="absolute bottom-2 left-2 text-xs text-text-secondary">{status}</span>
        </div>
      ))}
    </div>
  ),
};

export const ProgressBarStates: Story = {
  render: () => (
    <div className="flex w-64 flex-col gap-4">
      {[0, 25, 60, 100].map((p) => (
        <div key={p}>
          <span className="text-xs text-text-secondary">{p}%</span>
          <CardProgressBar progress={p} />
        </div>
      ))}
    </div>
  ),
};

export const MetadataSizes: Story = {
  render: () => (
    <div className="flex items-start gap-6">
      {(['small', 'medium', 'large'] as CardSize[]).map((size) => (
        <div key={size} className="w-64 rounded-xl bg-surface-bg">
          <CardMetadata
            data={sampleData}
            fields={resolveVisibleFields(
              [...DEFAULT_VISIBLE_ASSET_FIELDS, 'duration', 'description'],
              sampleData.type
            )}
            size={size}
          />
        </div>
      ))}
    </div>
  ),
};

function ComposedCard({ status, progress }: { status?: AssetStatus; progress?: number }) {
  const [selected, setSelected] = useState(false);
  return (
    <div className="w-64">
      <CardRoot aria-label={sampleData.filename} onPress={noop} isSelected={selected}>
        <CardMedia aspectRatio="square" letterboxSrc={sampleData.thumbnail}>
          <MediaRenderer data={{ ...sampleData, status }} size="medium" thumbnailScale="fit" />
          <CardOverlay />
          <CardStatusChip status={status} className={selected ? 'left-9' : undefined} />
          <CardBadges badges={[sampleData.fileType, sampleData.duration ?? '']} />
          <CardSelectionCheckbox
            name={sampleData.filename}
            isSelected={selected}
            onChange={setSelected}
          />
        </CardMedia>
        <CardProgressBar progress={progress} />
        <CardMetadata
          data={sampleData}
          fields={resolveVisibleFields(DEFAULT_VISIBLE_ASSET_FIELDS, sampleData.type)}
          size="medium"
        />
        <CardActionBar data={sampleData} actions={sampleActions} />
      </CardRoot>
    </div>
  );
}

export const ComposedExample: Story = {
  render: () => (
    <div className="flex flex-wrap gap-6">
      <ComposedCard />
      <ComposedCard status="processing" progress={62} />
      <ComposedCard status="quarantined" />
    </div>
  ),
};
