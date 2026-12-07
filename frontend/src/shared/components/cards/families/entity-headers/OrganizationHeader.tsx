/**
 * OrganizationHeader — Square logo + name + industry.
 *
 * Uses organization gradient tokens for background.
 *
 * Requirements: 7.2, 7.3, 13.5
 */

import { clsx } from 'clsx';
import { Avatar, Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { getEntityGradientTokens, tokenVar } from '../../tokens';
import { TEXT_SIZE_MAP } from '../entity-constants';
import type { EntityCardHeaderProps } from '../entity-types';

export function OrganizationHeader({ entity, size }: EntityCardHeaderProps) {
  useI18n('entities');
  const gradient = getEntityGradientTokens('organization');
  const textSizes = TEXT_SIZE_MAP[size];

  return (
    <div
      className="relative flex items-center gap-3 p-3"
      style={{
        background: `linear-gradient(135deg, ${tokenVar(gradient.from)}, ${tokenVar(gradient.to)})`,
      }}
      data-testid="entity-header-organization"
    >
      <Avatar
        src={entity.thumbnail}
        alt={entity.name}
        initials={entity.name.charAt(0).toUpperCase()}
        size={size === 'small' ? 'sm' : size === 'large' ? 'lg' : 'md'}
      />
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
