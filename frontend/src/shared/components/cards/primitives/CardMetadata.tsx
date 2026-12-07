/**
 * CardMetadata — ordered, registry-driven metadata section.
 *
 * Renders the resolved FieldDefinitions in preference order with the
 * omit-empty rule: a field whose accessor yields undefined / '' / []
 * renders nothing (no dangling labels). `filename` renders as the card
 * title (no label); `tags` render as chips.
 *
 * Every selected field renders — visibility is controlled explicitly via
 * the Fields dropdown, never silently truncated by card size.
 */

import { clsx } from 'clsx';
import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { AssetCardData, CardSize } from '../types';
import type { FieldDefinition } from '../fields/registry';

/** Maximum number of visible tag chips before the +N overflow chip. */
export const MAX_VISIBLE_TAGS = 3;

const TEXT_SIZE: Record<CardSize, { title: string; body: string }> = {
  small: { title: 'text-xs', body: 'text-[10px]' },
  medium: { title: 'text-sm', body: 'text-xs' },
  large: { title: 'text-base', body: 'text-sm' },
};

export interface CardMetadataProps {
  data: AssetCardData;
  /** Resolved, ordered definitions (resolveVisibleFields output). */
  fields: FieldDefinition[];
  size: CardSize;
  className?: string;
}

function TagChips({ tags, size }: { tags: string[]; size: CardSize }) {
  const visible = tags.slice(0, MAX_VISIBLE_TAGS);
  const overflow = tags.length - visible.length;
  return (
    <div className="flex flex-wrap gap-1" data-field="tags">
      {visible.map((tag) => (
        <Chip key={tag} size={size === 'large' ? 'md' : 'sm'}>
          {tag}
        </Chip>
      ))}
      {overflow > 0 && <Chip size={size === 'large' ? 'md' : 'sm'}>+{overflow}</Chip>}
    </div>
  );
}

export function CardMetadata({ data, fields, size, className }: CardMetadataProps) {
  const { t } = useI18n('assets');
  const text = TEXT_SIZE[size];

  // Resolve values with the omit-empty rule — a field without data renders
  // nothing (no dangling labels).
  const title = fields.find((f) => f.id === 'filename');
  const rows = fields
    .filter((f) => f.id !== 'filename')
    .map((f) => ({ def: f, value: f.accessor(data) }))
    .filter(
      (r) =>
        r.value !== undefined && r.value !== '' && !(Array.isArray(r.value) && r.value.length === 0)
    );

  if (!title && rows.length === 0) return null;

  return (
    <div className={clsx('flex min-w-0 flex-col gap-1 p-2.5', className)} data-slot="card-metadata">
      {title && (
        <h3
          className={clsx('truncate font-medium text-card-metadata-value', text.title)}
          title={data.filename}
        >
          {data.filename}
        </h3>
      )}
      {rows.map(({ def, value }) =>
        def.id === 'tags' ? (
          <TagChips key={def.id} tags={value as string[]} size={size} />
        ) : (
          <div
            key={def.id}
            className={clsx('flex min-w-0 items-baseline gap-1.5', text.body)}
            data-field={def.id}
          >
            <span className="shrink-0 text-card-metadata-label">{t(def.labelKey)}</span>
            <span className="truncate text-card-metadata-value">{value as string}</span>
          </div>
        )
      )}
    </div>
  );
}
