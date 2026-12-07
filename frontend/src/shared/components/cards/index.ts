/**
 * Card System — Barrel Export
 *
 * Single entry point for the card system: compound primitives, family
 * composers, registries, config context, toolbar dropdowns and types.
 *
 * Usage:
 *   import { AssetCard, Card, CardConfigProvider, type AssetCardData }
 *     from '@/shared/components/cards';
 */

// Compound Primitives

export {
  Card,
  CardRoot,
  CardMedia,
  CardMetadata,
  CardActionBar,
  CardBadges,
  CardStatusChip,
  CardProgressBar,
  CardSelectionCheckbox,
  CardOverlay,
  useCardInteraction,
} from './primitives';

// Family Composers

export {
  AssetCard,
  CompactAssetCard,
  CollectionCard,
  CompactCollectionCard,
  EntityCard,
  CompactEntityCard,
  SegmentCard,
  namespaceLabel,
  getHeaderComponent,
  REGISTERED_ENTITY_TYPES,
} from './families';
export type {
  AssetCardProps,
  CompactAssetCardProps,
  CollectionCardProps,
  CompactCollectionCardProps,
  EntityCardProps,
  CompactEntityCardProps,
  SegmentCardProps,
  EntityCardData,
  EntityMetadataField,
  EntityRelationship,
  EntityCardHeaderProps,
  EntityHeaderRenderer,
} from './families';

// Virtual Grid Engine

export {
  VirtualCardGrid,
  VirtualCardList,
  CardGridSkeleton,
  useGridColumns,
  useRangeSelection,
  useAssetRangeSelectionController,
  useCardPressHandler,
  useInfiniteScrollTrigger,
  MIN_COLUMN_WIDTHS,
  COMPACT_MIN_WIDTHS,
  GRID_GAP,
  LIST_ROW_HEIGHTS,
} from './grid';
export type {
  VirtualCardGridProps,
  VirtualCardListProps,
  CardGridSkeletonProps,
  CardSelectionController,
  RangeSelectionSnapshot,
} from './grid';

// Config Context + Orientation

export { CardConfigProvider, useCardConfig } from './context/CardConfigContext';
export type { CardConfigProviderProps } from './context/CardConfigContext';
export { CONTEXT_ORIENTATION, resolveOrientation } from './context/orientation';

// Field Registry

export {
  FIELD_REGISTRY,
  DEFAULT_ASSET_FIELD_ORDER,
  DEFAULT_VISIBLE_ASSET_FIELDS,
  DEFAULT_COLLECTION_FIELD_ORDER,
  isMetadataFieldId,
  resolveVisibleFields,
} from './fields/registry';
export type { MetadataFieldId, CollectionFieldId, FieldDefinition } from './fields/registry';

// Actions

export { useAssetCardActions } from './actions/useAssetCardActions';
export { useCollectionCardActions } from './actions/useCollectionCardActions';
export { useEntityCardActions } from './actions/useEntityCardActions';
export { ACTIONS_BY_CONTEXT, ACTION_ICONS, INLINE_ACTION_COUNT } from './actions/registry';
export { AddToCollectionDialog } from './actions/AddToCollectionDialog';

// Media Registry

export { MediaRenderer } from './media/MediaRenderer';
export { CARD_MEDIA_REGISTRY, resolveMediaEntry, FALLBACK_MEDIA_ENTRY } from './media/registry';
export type { CardMediaEntry, CardMediaRendererProps } from './media/registry';
export { useCardPlayerIsPlayingForItem } from './media/activeCardPlayer';

// Status

export { resolveStatusChip, CHIP_LABEL_KEYS, RECEIVING_STORAGE_STATUS } from './status/statusChip';
export type { ChipKind } from './status/statusChip';
export { useAssetStatusLive } from './status/useAssetStatusLive';
export { isAssetStatusFrame, ASSET_STATUS_FRAME_TYPE } from './status/wsContract';
export type { AssetStatusFrame } from './status/wsContract';

// Toolbar / Configuration Components

export { AppearanceDropdown } from './AppearanceDropdown';
export { FieldsDropdown } from './FieldsDropdown';
export { SortDropdown } from './SortDropdown';
export { ViewModeToggle } from './ViewModeToggle';

// Layout Components

export { CardSkeleton } from './CardSkeleton';

// Shared Types

export type {
  AssetCardData,
  SegmentCardData,
  SegmentCardAction,
  CollectionCardData,
  BaseCardProps,
  CardSize,
  AspectRatio,
  ThumbnailScale,
  CardInteractionState,
  CardOrientation,
  CardDensity,
  CardInteractionMode,
  CardScreenContext,
  CardConfig,
  CardAction,
  CardActionId,
  GenericCardAction,
} from './types';

export { CollectionFieldsDropdown } from './CollectionFieldsDropdown';
export type { CollectionFieldsDropdownProps } from './CollectionFieldsDropdown';

export { toAssetSegmentRef, type SegmentCardRef } from './segmentRef';
