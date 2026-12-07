/**
 * Card primitives — compound building blocks for card family composers.
 *
 * Usage:
 *   import { Card } from '@/shared/components/cards';
 *   <Card.Root ...><Card.Media ...>...</Card.Media><Card.Metadata ... /></Card.Root>
 */

import { CardRoot } from './CardRoot';
import { CardMedia } from './CardMedia';
import { CardMetadata } from './CardMetadata';
import { CardActionBar } from './CardActionBar';
import { CardBadges } from './CardBadges';
import { CardStatusChip } from './CardStatusChip';
import { CardProgressBar } from './CardProgressBar';
import { CardSelectionCheckbox } from './CardSelectionCheckbox';
import { CardOverlay } from './CardOverlay';

export { CardRoot } from './CardRoot';
export type { CardRootProps } from './CardRoot';
export { CardMedia } from './CardMedia';
export type { CardMediaProps } from './CardMedia';
export { CardMetadata, MAX_VISIBLE_TAGS } from './CardMetadata';
export type { CardMetadataProps } from './CardMetadata';
export { CardActionBar } from './CardActionBar';
export type { CardActionBarProps } from './CardActionBar';
export { CardBadges } from './CardBadges';
export type { CardBadgesProps } from './CardBadges';
export { CardStatusChip } from './CardStatusChip';
export type { CardStatusChipProps } from './CardStatusChip';
export { CardProgressBar } from './CardProgressBar';
export type { CardProgressBarProps } from './CardProgressBar';
export { CardSelectionCheckbox } from './CardSelectionCheckbox';
export type { CardSelectionCheckboxProps } from './CardSelectionCheckbox';
export { CardOverlay } from './CardOverlay';
export type { CardOverlayProps } from './CardOverlay';
export { useCardInteraction, CardInteractionProvider } from './CardInteractionContext';
export type { CardInteractionState } from './CardInteractionContext';

/** Namespace export — `Card.Root`, `Card.Media`, ... */
export const Card = {
  Root: CardRoot,
  Media: CardMedia,
  Metadata: CardMetadata,
  ActionBar: CardActionBar,
  Badges: CardBadges,
  StatusChip: CardStatusChip,
  ProgressBar: CardProgressBar,
  SelectionCheckbox: CardSelectionCheckbox,
  Overlay: CardOverlay,
} as const;
