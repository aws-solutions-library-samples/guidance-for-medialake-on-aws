/**
 * CollectionHeader: what a collection is, before what is in it.
 *
 * Name, description and type; the three cover slots with where each comes from; the caller's
 * permission and, when it is inherited, the ancestor it comes from; and the counts with the
 * time they were taken (the rollup lags by about a second, so the header says "as of").
 */

import { useMemo } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { ImageIcon, Upload } from 'lucide-react';
import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatRelativeTime } from '@/shared/utils/format';
import { useCollectionType } from '../api';
import { useCoverImages } from '../cover/useCoverImages';
import { COVER_SLOTS } from '../types';
import { COLLECTION_DETAIL_ROUTE } from '../paths';
import type { Collection, CoverSlot } from '../types';
import { typeName } from '../typeName';

export interface CollectionHeaderProps {
  collection: Collection;
  /** Readable ancestors, root first, to name the source of an inherited permission. */
  ancestors: Collection[];
  isShared: boolean;
}

/** The asset or entity a slot shows, as a hydration input; none for an upload. */
export { coverHydrationInput as coverInput } from '../cover/useCoverImages';

function CoverSlots({ collection }: { collection: Collection }) {
  const { t } = useI18n(['collections', 'common']);
  const entries = useMemo(
    () => COVER_SLOTS.map((slot) => ({ id: slot, view: collection.cover[slot] })),
    [collection.cover]
  );
  const images = useCoverImages(entries);
  const imageOf = (slot: CoverSlot): string | undefined => images[slot];

  return (
    <ul className="flex flex-wrap gap-3" aria-label={t('HEADER.COVERS')} data-testid="cover-slots">
      {COVER_SLOTS.map((slot) => {
        const view = collection.cover[slot];
        const image = imageOf(slot);
        return (
          <li key={slot} className="w-24" data-testid={`cover-slot-${slot}`}>
            <div className="flex aspect-square items-center justify-center overflow-hidden rounded-md border border-[var(--color-border)] bg-[var(--color-surface-secondary)]">
              {image ? (
                <img src={image} alt="" className="h-full w-full object-cover" loading="lazy" />
              ) : view.source === 'upload' ? (
                <Upload className="h-5 w-5 text-[var(--color-text-secondary)]" aria-hidden="true" />
              ) : (
                <ImageIcon
                  className="h-5 w-5 text-[var(--color-text-secondary)]"
                  aria-hidden="true"
                />
              )}
            </div>
            <p className="mt-1 text-xs text-[var(--color-text)]">
              {t(`HEADER.SLOT_${slot.toUpperCase()}`)}
            </p>
            <p className="text-xs text-[var(--color-text-secondary)]" data-testid="cover-source">
              {t(`HEADER.SOURCE_${view.source.toUpperCase()}`)}
            </p>
          </li>
        );
      })}
    </ul>
  );
}

export function CollectionHeader({ collection, ancestors, isShared }: CollectionHeaderProps) {
  const { t } = useI18n(['collections', 'common']);
  const type = useCollectionType(collection.typeId, {
    // Without the types right the badge shows the type id.
    expectedStatuses: [403],
  });
  const { myPermission, counts } = collection;
  const source = myPermission.inherited
    ? ancestors.find((ancestor) => ancestor.id === myPermission.sourceId)
    : undefined;

  return (
    <header className="space-y-4" data-testid="collection-header">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <h1 className="text-3xl font-bold text-[var(--color-text)] md:text-4xl">
            {collection.name}
          </h1>
          <Badge variant="default" data-testid="collection-type">
            {type.data ? typeName(type.data, t) : collection.typeId}
          </Badge>
          {isShared && <Badge variant="default">{t('DETAIL.SHARED_BADGE')}</Badge>}
        </div>
        {collection.description && (
          <p className="mt-2 max-w-3xl text-[var(--color-text-secondary)]">
            {collection.description}
          </p>
        )}
      </div>

      <dl className="flex flex-wrap gap-x-8 gap-y-2 text-sm">
        <div data-testid="header-permission">
          <dt className="text-xs text-[var(--color-text-secondary)]">{t('HEADER.YOUR_ACCESS')}</dt>
          <dd className="text-[var(--color-text)]">
            {t(`HEADER.LEVEL_${myPermission.level.toUpperCase()}`)}
            {myPermission.inherited && (
              <span data-testid="permission-source">
                {' '}
                {source ? (
                  <>
                    {t('HEADER.INHERITED_FROM')}{' '}
                    <Link
                      to={COLLECTION_DETAIL_ROUTE}
                      params={{ collectionId: source.id }}
                      className="text-[var(--color-primary)] hover:underline"
                    >
                      {source.name}
                    </Link>
                  </>
                ) : (
                  t('HEADER.INHERITED')
                )}
              </span>
            )}
          </dd>
        </div>
        <div data-testid="header-counts">
          <dt className="text-xs text-[var(--color-text-secondary)]">{t('HEADER.CONTENTS')}</dt>
          <dd className="text-[var(--color-text)]">
            {t('COUNTS.ITEMS', { count: counts.itemCount })}
            {counts.subCollectionCount > 0 &&
              ` · ${t('COUNTS.COLLECTIONS', { count: counts.subCollectionCount })}`}
            {counts.subtreeItemCount > counts.itemCount &&
              ` · ${t('HEADER.IN_SUBTREE', { count: counts.subtreeItemCount })}`}
            {collection.shareCount > 0 &&
              ` · ${t('DETAIL.SHARED_WITH', { count: collection.shareCount })}`}
            {counts.asOf && (
              <span
                className="ml-1 text-xs text-[var(--color-text-secondary)]"
                data-testid="counts-as-of"
              >
                ({t('HEADER.AS_OF', { when: formatRelativeTime(counts.asOf) })})
              </span>
            )}
          </dd>
        </div>
      </dl>

      <CoverSlots collection={collection} />
    </header>
  );
}
