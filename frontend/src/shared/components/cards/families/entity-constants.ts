/**
 * Entity card constants — canonical home (moved from EntityCard/constants.ts
 * during the asset-card-system redesign; the old module is deleted at the
 * cutover).
 */

import type { CardSize } from '../types';

/** Maximum number of metadata fields displayed per card size */
export const ENTITY_FIELD_LIMITS: Record<CardSize, number> = {
  small: 2,
  medium: 3,
  large: 5,
};

/** Maximum number of visible tag chips in entity metadata */
export const MAX_ENTITY_TAGS = 2;

/** Text size classes per card size */
export const TEXT_SIZE_MAP: Record<CardSize, { title: string; body: string; caption: string }> = {
  small: { title: 'text-xs', body: 'text-xs', caption: 'text-[10px]' },
  medium: { title: 'text-sm', body: 'text-xs', caption: 'text-xs' },
  large: { title: 'text-base', body: 'text-sm', caption: 'text-xs' },
};

/** Icon size in pixels per card size */
export const ICON_SIZE_MAP: Record<CardSize, number> = {
  small: 12,
  medium: 14,
  large: 16,
};

/** Header height classes per card size */
export const HEADER_HEIGHT_MAP: Record<CardSize, string> = {
  small: 'h-20',
  medium: 'h-28',
  large: 'h-36',
};
