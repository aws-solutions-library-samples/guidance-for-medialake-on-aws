/**
 * MoveCollectionDialog — reparent a collection, or promote it to the top level.
 *
 * The destination is chosen in `CollectionParentPicker`: a lazy tree and a search over every
 * collection the caller can read, not just the first page of the list. It hides the collection
 * itself and its descendants (a cycle). Choosing the current parent is a no-op, so Move stays
 * disabled for it.
 *
 * There is no depth limit. A move changes who can read the subtree, so Move first opens the
 * access-change confirmation (`MoveAccessDialog`, from `move-preview`); only its Move calls
 * the API.
 */

import { useState } from 'react';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useMoveCollection } from '../api';
import { MoveAccessDialog } from '../tree/MoveAccessDialog';
import type { CollectionSummary } from '../types';
import { CollectionParentPicker, type ParentChoice } from './CollectionParentPicker';

export interface MoveCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Anything with these four fields: a summary, or a tree row. */
  collection: Pick<CollectionSummary, 'id' | 'name' | 'parentId' | 'version'> | null;
}

/** Keyed remount reseeds the target; see CollectionFormDialog for why. */
export function MoveCollectionDialog(props: MoveCollectionDialogProps) {
  return <MoveCollectionBody key={`${props.isOpen}-${props.collection?.id ?? ''}`} {...props} />;
}

function MoveCollectionBody({ isOpen, onClose, collection }: MoveCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const moveCollection = useMoveCollection();
  const [target, setTarget] = useState<ParentChoice>({
    id: collection?.parentId ?? null,
    name: null,
  });
  const [confirming, setConfirming] = useState(false);

  const isNoOp = target.id === (collection?.parentId ?? null);

  const handleMove = () => {
    if (!collection || isNoOp) return;
    moveCollection.mutate(
      {
        id: collection.id,
        data: {
          parentId: target.id,
          expectedVersion: collection.version,
        },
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
        {collection && (
          <CollectionParentPicker movingId={collection.id} value={target} onChange={setTarget} />
        )}
        <p className="text-xs text-[var(--color-text-secondary)]">{t('MOVE.HINT')}</p>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={moveCollection.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={() => setConfirming(true)}
          isDisabled={isNoOp || moveCollection.isPending}
          data-testid="move-confirm"
        >
          {t('MOVE.CONFIRM')}
        </Button>
      </div>
      <MoveAccessDialog
        isOpen={confirming}
        collectionId={collection?.id ?? null}
        collectionName={collection?.name ?? ''}
        parentId={target.id}
        destinationName={target.id === null ? t('MOVE.TOP_LEVEL') : target.name}
        isPending={moveCollection.isPending}
        onCancel={() => setConfirming(false)}
        onConfirm={handleMove}
      />
    </Dialog>
  );
}
