/**
 * DefaultHeader — Generic icon + name (universal fallback).
 *
 * Used for any entity type not in the header registry.
 * Uses default gradient tokens for background.
 *
 * Requirements: 7.3, 13.5
 */

import { clsx } from 'clsx';
import { FileTextIcon } from 'lucide-react';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { getEntityGradientTokens, tokenVar } from '../../tokens';
import { TEXT_SIZE_MAP, ICON_SIZE_MAP } from '../entity-constants';
import type { EntityCardHeaderProps } from '../entity-types';

export function DefaultHeader({ entity, size }: EntityCardHeaderProps) {
  useI18n('entities');
  const gradient = getEntityGradientTokens(entity.entityTypeId);
  const textSizes = TEXT_SIZE_MAP[size];
  const iconSize = ICON_SIZE_MAP[size] * 2;

  return (
    <div
      className="relative flex items-center gap-3 p-3"
      style={{
        background: `linear-gradient(135deg, ${tokenVar(gradient.from)}, ${tokenVar(gradient.to)})`,
      }}
      data-testid="entity-header-default"
    >
      <div className="flex items-center justify-center shrink-0 rounded-lg bg-[var(--color-surface)]/30 p-2">
        <FileTextIcon size={iconSize} className="text-[var(--color-text)]" />
      </div>
      <div className="min-w-0 flex-1">
        <p className={clsx(textSizes.title, 'font-semibold text-[var(--color-text)] truncate')}>
          {entity.name}
        </p>
        {entity.headerFields?.subtitle && (
          <p className={clsx(textSizes.body, 'text-[var(--color-text-secondary)] truncate')}>
            {entity.headerFields.subtitle}
          </p>
        )}
        {entity.headerFields?.badgeText && (
          <Badge variant={entity.headerFields.badgeVariant ?? 'default'} className="mt-1">
            {entity.headerFields.badgeText}
          </Badge>
        )}
      </div>
    </div>
  );
}
