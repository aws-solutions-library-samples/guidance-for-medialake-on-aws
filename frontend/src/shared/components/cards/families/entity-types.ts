/**
 * Entity card data types — canonical home (moved from EntityCard/types.ts
 * during the asset-card-system redesign; the old module is deleted at the
 * cutover).
 */

import type { ComponentType } from 'react';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import type { CardSize } from '../types';

/** Schema-defined metadata field for display on cards */
export interface EntityMetadataField {
  key: string;
  label: string;
  value: string | number | boolean;
  fieldType: 'text' | 'number' | 'date' | 'boolean' | 'select' | 'tags' | 'duration' | 'location';
}

/** Typed relationship link with count */
export interface EntityRelationship {
  type: string;
  label: string;
  count: number;
  icon?: string;
}

/** Everything a card needs to render an entity */
export interface EntityCardData {
  id: string;
  entityTypeId: string;
  entityTypeName: string;
  entityTypeIcon?: string;
  name: string;
  aliases?: string[];
  thumbnail?: string;
  /**
   * The primary asset's type (`video` / `audio` / …) when {@link thumbnail}
   * came from the entity's primary asset — lets the card render TYPED art
   * (the pooled inline player) instead of a still. Absent for curated key
   * art and for entities with no art.
   */
  thumbnailAssetType?: string;
  /** The primary asset behind typed art — the playback-resolve target. */
  thumbnailAssetId?: string;
  status: 'active' | 'inactive' | 'deprecated';
  confidence?: number;
  origin?: 'manual' | 'workflow';
  isFavorited?: boolean;
  createdAt: string;
  updatedAt: string;
  relationships: EntityRelationship[];
  displayFields: EntityMetadataField[];
  headerFields?: {
    subtitle?: string;
    secondaryText?: string;
    avatarShape?: 'circle' | 'rounded';
    badgeText?: string;
    badgeVariant?: BadgeVariant;
  };
}

/** Props every entity header renderer receives (entity-headers registry). */
export interface EntityCardHeaderProps {
  entity: EntityCardData;
  size: CardSize;
  isHovered: boolean;
}

/** Header renderer registry entry */
export interface EntityHeaderRenderer {
  typeIds: string[];
  component: ComponentType<EntityCardHeaderProps>;
}
