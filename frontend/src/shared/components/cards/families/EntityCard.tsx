/**
 * EntityCard — schema-driven entity card composer.
 *
 * Horizontal by context (CONTEXT_ORIENTATION.entity), header rendered
 * through the entity-headers registry (moved intact), metadata plugs
 * entity.displayFields into the ordered-fields renderer via the existing
 * entityFields preferences (useEntityVisibleFields).
 *
 * Zero framer-motion — the pre-redesign whileHover lift is replaced by
 * CardRoot's surface hover transform.
 */

import { useMemo, createElement } from 'react';
import { clsx } from 'clsx';
import type { PressEvent } from 'react-aria';
import { CheckIcon, XIcon, LinkIcon } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import { useEntityVisibleFields, useShowEntityMetadata } from '@/stores/cardPreferencesStore';
import { CardRoot, useCardInteraction } from '../primitives';
import { useCardConfig } from '../context/CardConfigContext';
import { getHeaderComponent } from './entity-headers';
import {
  ENTITY_FIELD_LIMITS,
  MAX_ENTITY_TAGS,
  TEXT_SIZE_MAP,
  ICON_SIZE_MAP,
} from './entity-constants';
import type { EntityCardData, EntityMetadataField } from './entity-types';
import type { CardSize } from '../types';

export interface EntityCardProps {
  data: EntityCardData;
  onPress?: (e: PressEvent) => void;
  onRelationshipClick?: (entityId: string, relationshipType: string) => void;
  className?: string;
}

/** Render a metadata field value based on its fieldType (ported). */
function FieldValue({ field, iconSize }: { field: EntityMetadataField; iconSize: number }) {
  switch (field.fieldType) {
    case 'boolean':
      return field.value ? (
        <CheckIcon size={iconSize} className="text-success" data-testid="field-boolean-check" />
      ) : (
        <XIcon size={iconSize} className="text-danger" data-testid="field-boolean-x" />
      );
    case 'tags': {
      const tagValue = String(field.value);
      const tags = tagValue.includes(',') ? tagValue.split(',').map((t) => t.trim()) : [tagValue];
      const visible = tags.slice(0, MAX_ENTITY_TAGS);
      const overflow = tags.length - MAX_ENTITY_TAGS;
      return (
        <span className="flex flex-wrap items-center gap-1" data-testid="field-tags-value">
          {visible.map((tag) => (
            <Chip key={tag} size="sm" variant="soft">
              {tag}
            </Chip>
          ))}
          {overflow > 0 && (
            <Chip size="sm" variant="soft">
              {`+${overflow}`}
            </Chip>
          )}
        </span>
      );
    }
    default:
      return (
        <span className="truncate" data-testid="field-string-value">
          {String(field.value)}
        </span>
      );
  }
}

/** Header adapter — the registry components take an isHovered prop. */
function EntityHeader({ data, size }: { data: EntityCardData; size: CardSize }) {
  const { isHovered } = useCardInteraction();
  // createElement keeps the React Compiler happy: assigning the looked-up
  // component to a capitalized variable reads as "creating a component
  // during render" to its lint.
  return createElement(getHeaderComponent(data.entityTypeId), { entity: data, size, isHovered });
}

function EntityMetadata({
  data,
  size,
  onRelationshipClick,
}: {
  data: EntityCardData;
  size: CardSize;
  onRelationshipClick?: (entityId: string, relationshipType: string) => void;
}) {
  const orderedKeys = useEntityVisibleFields(data.entityTypeId);
  const text = TEXT_SIZE_MAP[size];
  const iconSize = ICON_SIZE_MAP[size];

  // Ordered prefs filter displayFields; null prefs = schema order as-is.
  const visibleFields = useMemo(() => {
    const limit = ENTITY_FIELD_LIMITS[size];
    if (!orderedKeys) return data.displayFields.slice(0, limit);
    const byKey = new Map(data.displayFields.map((f) => [f.key, f]));
    return orderedKeys
      .map((key) => byKey.get(key))
      .filter((f): f is EntityMetadataField => f !== undefined)
      .slice(0, limit);
  }, [data.displayFields, orderedKeys, size]);

  if (visibleFields.length === 0 && data.relationships.length === 0) return null;

  return (
    <div className="space-y-1.5 px-3 py-2" data-testid="entity-card-metadata">
      {visibleFields.map((field) => (
        <div
          key={field.key}
          className={clsx(
            'flex min-w-0 items-center gap-1.5',
            text.body,
            'text-card-metadata-label'
          )}
          data-testid={`entity-field-${field.key}`}
          data-field-type={field.fieldType}
        >
          <span className="shrink-0 opacity-70">{field.label}:</span>
          <FieldValue field={field} iconSize={iconSize} />
        </div>
      ))}

      {data.relationships.length > 0 && (
        <div
          className="flex flex-wrap items-center gap-1.5 pt-1"
          data-testid="entity-relationships"
        >
          {data.relationships.map((rel) => (
            <button
              key={rel.type}
              type="button"
              className={clsx(
                'inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5',
                'bg-[var(--color-surface)]/50 hover:bg-[var(--color-surface)]',
                'text-card-metadata-label transition-colors hover:text-card-metadata-value',
                text.caption
              )}
              onClick={(e) => {
                e.stopPropagation();
                onRelationshipClick?.(data.id, rel.type);
              }}
              onPointerDown={(e) => e.stopPropagation()}
              onPointerUp={(e) => e.stopPropagation()}
              data-testid={`relationship-${rel.type}`}
            >
              <LinkIcon size={iconSize - 2} className="shrink-0" />
              <span>{rel.count}</span>
              <span>{rel.label}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function EntityCard({ data, onPress, onRelationshipClick, className }: EntityCardProps) {
  const config = useCardConfig();
  const showEntityMetadata = useShowEntityMetadata();
  const horizontal = config.orientation === 'horizontal';

  return (
    <CardRoot
      aria-label={data.name}
      onPress={onPress}
      className={clsx(horizontal && '!flex-row items-stretch', className)}
      data-testid="entity-card"
    >
      <div
        className={clsx(
          horizontal && 'w-2/5 min-w-0 shrink-0 border-r border-card-actionbar-border'
        )}
      >
        <EntityHeader data={data} size={config.size} />
      </div>
      {config.showMetadata && showEntityMetadata && (
        <div className="min-w-0 flex-1">
          <EntityMetadata
            data={data}
            size={config.size}
            onRelationshipClick={onRelationshipClick}
          />
        </div>
      )}
    </CardRoot>
  );
}
