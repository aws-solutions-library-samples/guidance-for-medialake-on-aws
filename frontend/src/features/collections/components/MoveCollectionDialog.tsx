/**
 * MoveCollectionDialog — reparent a collection, or promote it to the top level.
 *
 * The picker filters out choices the backend would reject, so the user is not
 * offered a move that returns an error:
 *
 * * **itself** — a collection cannot be its own parent;
 * * **its own descendants** — that would create a cycle. Descendants are detected
 *   via `ancestorIds`, which the API denormalises onto every collection precisely
 *   so a subtree check does not need a recursive walk;
 * * **its current parent** — offering it implies a change that would be a no-op.
 *
 * Depth is still enforced server-side, so a move that would exceed the nesting
 * limit is reported rather than pre-filtered — the limit depends on the target's
 * full ancestry, which this dialog does not have for every candidate.
 */

import { useState } from 'react';
import { Button, Dialog, Select, SelectItem, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useCollections, useMoveCollection } from '../api';
import type { Collection } from '../types';

/** Sentinel for "no parent" — RAC Select keys must be strings. */
const ROOT_KEY = '__root__';

export interface MoveCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collection: Collection | null;
}

/** Keyed remount reseeds the target; see CollectionFormDialog for why. */
export function MoveCollectionDialog(props: MoveCollectionDialogProps) {
  return (
    <MoveCollectionBody
      key={`${props.isOpen}-${props.collection?.collectionId ?? ''}`}
      {...props}
    />
  );
}

function MoveCollectionBody({ isOpen, onClose, collection }: MoveCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const { data: all } = useCollections();
  const moveCollection = useMoveCollection();
  const [target, setTarget] = useState<string>(collection?.parentCollectionId ?? ROOT_KEY);

  const candidates = (all ?? []).filter((c) => {
    if (!collection) return false;
    if (c.collectionId === collection.collectionId) return false;
    // A descendant carries this collection in its ancestry.
    if (c.ancestorIds?.includes(collection.collectionId)) return false;
    return true;
  });

  const options = [
    { id: ROOT_KEY, label: t('MOVE.TOP_LEVEL') },
    ...candidates.map((c) => ({ id: c.collectionId, label: c.name })),
  ];

  const currentParent = collection?.parentCollectionId ?? ROOT_KEY;
  const isNoOp = target === currentParent;

  const handleMove = () => {
    if (!collection || isNoOp) return;
    moveCollection.mutate(
      {
        collectionId: collection.collectionId,
        parentCollectionId: target === ROOT_KEY ? null : target,
      },
      {
        onSuccess: () => {
          toast.success(t('MOVE.SUCCESS'));
          onClose();
        },
        // Depth and any race on the target are enforced server-side.
        onError: () => toast.error(t('MOVE.ERROR')),
      }
    );
  };

  // One title for both the visible heading and the dialog's accessible name — see
  // CollectionFormDialog for why a heading inside the dialog does not name it.
  const title = collection ? t('MOVE.TITLE_NAMED', { name: collection.name }) : t('MOVE.TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>

      <div className="mt-4 space-y-3">
        <Select
          label={t('MOVE.NEW_PARENT')}
          selectedKey={target}
          onSelectionChange={(k) => k && setTarget(k)}
          items={options}
          data-testid="move-parent-select"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
        <p className="text-xs text-[var(--color-text-secondary)]">{t('MOVE.HINT')}</p>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={moveCollection.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleMove}
          isDisabled={isNoOp || moveCollection.isPending}
          isPending={moveCollection.isPending}
          data-testid="move-confirm"
        >
          {t('MOVE.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
