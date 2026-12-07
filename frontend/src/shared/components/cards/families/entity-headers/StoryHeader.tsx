/**
 * StoryHeader — Title prominence + status badge.
 *
 * Reused for both story and script entity types.
 * Uses default gradient tokens for background.
 *
 * Requirements: 7.2, 7.3, 13.5
 */

import { clsx } from 'clsx';
import { BookOpenIcon } from 'lucide-react';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { getEntityGradientTokens, tokenVar } from '../../tokens';
import { TEXT_SIZE_MAP, ICON_SIZE_MAP } from '../entity-constants';
import type { EntityCardHeaderProps } from '../entity-types';

export function StoryHeader({ entity, size }: EntityCardHeaderProps) {
  useI18n('entities');
  const gradient = getEntityGradientTokens(entity.entityTypeId);
  const textSizes = TEXT_SIZE_MAP[size];
  const iconSize = ICON_SIZE_MAP[size];

  return (
    <div
      className="relative flex flex-col gap-1.5 p-3"
      style={{
        background: `linear-gradient(135deg, ${tokenVar(gradient.from)}, ${tokenVar(gradient.to)})`,
      }}
      data-testid="entity-header-story"
    >
      <div className="flex items-center gap-1.5">
        <BookOpenIcon size={iconSize} className="text-[var(--color-text-secondary)] shrink-0" />
        <span
          className={clsx(
            textSizes.caption,
            'text-[var(--color-text-secondary)] uppercase tracking-wide'
          )}
        >
          {entity.entityTypeName}
        </span>
      </div>
      <p
        className={clsx(
          size === 'large' ? 'text-lg' : textSizes.title,
          'font-bold text-[var(--color-text)] line-clamp-2'
        )}
      >
        {entity.name}
      </p>
      {entity.headerFields?.badgeText && (
        <Badge variant={entity.headerFields.badgeVariant ?? 'default'}>
          {entity.headerFields.badgeText}
        </Badge>
      )}
    </div>
  );
}
