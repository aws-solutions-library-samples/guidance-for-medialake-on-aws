/**
 * ItemCard: one item of a collection.
 *
 * What it shows depends on what hydration said about the target:
 *
 * - `found`: the title and thumbnail, opening the asset (a segment opens at its in point).
 * - `trashed`: "in trash", with no preview. The item stays in the collection.
 * - `no_access`: a placeholder that names nothing, so nothing about the target leaks.
 * - `not_found`: a placeholder saying it is gone.
 * - `pending`: hydration has not answered yet.
 *
 * An entity shows its name, a segment its range. Dragging a card reorders it (drop on a card to
 * land before it); Alt+Arrow moves it one place for the keyboard.
 */

import { type DragEvent, type KeyboardEvent } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import type { PressEvent } from 'react-aria';
import { GripVertical, Layers, Trash2, User } from 'lucide-react';
import { CardMedia, CardRoot, CardSelectionCheckbox } from '@/shared/components/cards';
import { Badge, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { CollectionActionSlot } from '../actions';
import type { CollectionSummary } from '../types';
import { displayOf, type GridItem } from './gridItems';
import { describeExtent, segmentSeconds } from './itemRef';

/** Pixels of title and footer under the media box. */
export const ITEM_CARD_CHROME = 64;

/** The data-transfer type carrying the ref keys of a card being dragged. */
export const ITEM_DRAG_TYPE = 'application/x-collection-item-refkeys';

export interface ItemCardProps {
  item: GridItem;
  collection: { id: string; name: string };
  /** When set, the type's `itemMenu` actions show in a menu on the card. */
  actionCollection?: CollectionSummary;
  isHydrating: boolean;
  isSelected: boolean;
  canRemove: boolean;
  canReorder: boolean;
  removing: boolean;
  onPress: (event: PressEvent) => void;
  onToggleSelect: () => void;
  onRemove: () => void;
  /** Alt+ArrowLeft / Alt+ArrowRight. */
  onStep: (step: -1 | 1) => void;
  onDragStart: (event: DragEvent) => void;
  onDropOn: (event: DragEvent) => void;
}

const UNAVAILABLE_KEY = {
  not_found: 'ITEMS.STATE_NOT_FOUND',
  no_access: 'ITEMS.STATE_NO_ACCESS',
  trashed: 'ITEMS.STATE_TRASHED',
} as const;

export function ItemCard({
  item,
  collection,
  actionCollection,
  isHydrating,
  isSelected,
  canRemove,
  canReorder,
  removing,
  onPress,
  onToggleSelect,
  onRemove,
  onStep,
  onDragStart,
  onDropOn,
}: ItemCardProps) {
  const { t } = useI18n(['collections', 'common']);
  const display = displayOf(item, item.hydrated);
  const unavailable =
    display.state === 'not_found' || display.state === 'no_access' || display.state === 'trashed';
  // A placeholder names nothing: the no-access state must not show an id or a title.
  const name =
    display.state === 'no_access'
      ? t('ITEMS.STATE_NO_ACCESS')
      : display.state === 'not_found'
        ? t('ITEMS.STATE_NOT_FOUND')
        : display.name;
  const range = describeExtent(item.ref);
  const opensAsset = item.kind !== 'entity' && display.state === 'found';
  const seek = segmentSeconds(item.ref);

  const onKeyDown = (event: KeyboardEvent) => {
    if (!canReorder || !event.altKey) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      onStep(event.key === 'ArrowLeft' ? -1 : 1);
    }
  };

  return (
    <div
      className="h-full"
      draggable={canReorder}
      onDragStart={onDragStart}
      onDragOver={(event) => {
        if (canReorder && event.dataTransfer.types.includes(ITEM_DRAG_TYPE)) event.preventDefault();
      }}
      onDrop={onDropOn}
      onKeyDown={onKeyDown}
      data-testid="item-card"
      data-ref-key={item.refKey}
      data-state={display.state}
    >
      <CardRoot aria-label={name} onPress={onPress} isSelected={isSelected} className="h-full">
        <CardSelectionCheckbox name={name} isSelected={isSelected} onChange={onToggleSelect} />
        <CardMedia aspectRatio="landscape">
          {display.imageUrl && !unavailable ? (
            <img
              src={display.imageUrl}
              alt=""
              className="h-full w-full object-cover"
              loading="lazy"
            />
          ) : (
            <div className="flex h-full w-full flex-col items-center justify-center gap-1 px-2 text-center text-xs text-[var(--color-text-secondary)]">
              {item.kind === 'entity' ? (
                <User className="h-5 w-5" aria-hidden="true" />
              ) : (
                <Layers className="h-5 w-5" aria-hidden="true" />
              )}
              <span data-testid="item-placeholder">
                {unavailable
                  ? t(UNAVAILABLE_KEY[display.state as keyof typeof UNAVAILABLE_KEY])
                  : display.state === 'pending' && isHydrating
                    ? t('LOADING')
                    : t('DETAIL.NO_PREVIEW')}
              </span>
            </div>
          )}
        </CardMedia>
        <div
          className="flex items-start justify-between gap-2 p-2"
          style={{ minHeight: ITEM_CARD_CHROME }}
        >
          <div className="min-w-0">
            {opensAsset ? (
              <Link
                to="/assets/$assetId"
                params={{ assetId: item.refId }}
                search={{
                  source: 'collection',
                  sourceId: collection.id,
                  sourceName: collection.name,
                  ...(seek ? { t: seek.start } : {}),
                }}
                className="block truncate text-sm font-medium text-[var(--color-text)] hover:underline"
                aria-label={t('DETAIL.OPEN_ITEM', { name })}
                data-testid="open-item"
                onClick={(event) => event.stopPropagation()}
              >
                {name}
              </Link>
            ) : (
              <p className="truncate text-sm font-medium text-[var(--color-text)]" title={name}>
                {name}
              </p>
            )}
            <div className="mt-1 flex flex-wrap items-center gap-1 text-xs text-[var(--color-text-secondary)]">
              {display.state === 'trashed' && (
                <Badge variant="warning" data-testid="item-trashed-badge">
                  {t('ITEMS.IN_TRASH')}
                </Badge>
              )}
              {item.kind === 'asset_segment' && (
                <span data-testid="item-segment">
                  {t('ITEMS.SEGMENT')}
                  {range ? `, ${range}` : ''}
                </span>
              )}
              {item.kind === 'entity' && <span>{t('ITEMS.ENTITY')}</span>}
              {item.fromRule && <span>{t('ITEMS.ADDED_BY_RULE')}</span>}
            </div>
          </div>
          <div className="flex shrink-0 items-center">
            {canReorder && (
              <span
                className="cursor-grab text-[var(--color-text-secondary)]"
                title={t('ITEMS.DRAG_TO_REORDER')}
                aria-hidden="true"
              >
                <GripVertical className="h-4 w-4" />
              </span>
            )}
            {actionCollection && (
              <CollectionActionSlot
                slot="itemMenu"
                collection={actionCollection}
                selection={[item.refKey]}
              />
            )}
            {canRemove && (
              <Button
                variant="ghost"
                size="sm"
                onPress={onRemove}
                isDisabled={removing}
                aria-label={t('DETAIL.REMOVE_ITEM', { name })}
                data-testid="remove-item"
              >
                <Trash2 className="h-4 w-4" />
              </Button>
            )}
          </div>
        </div>
      </CardRoot>
    </div>
  );
}
