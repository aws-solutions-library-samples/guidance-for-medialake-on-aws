/**
 * DeleteCollectionDialog — soft-delete, with an explicit choice about children.
 *
 * The API soft-deletes the collection together with its sub-collections, and the owner or
 * an admin can recover it. Items and assets are never deleted: removing a collection removes
 * grouping, not media. The dialog says both, and when there are sub-collections it says how
 * many go with it.
 */

import { AlertTriangle } from 'lucide-react';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDeleteCollection } from '../api';

export interface DeleteCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
  /** When above 0 the dialog says the sub-collections are deleted with it. */
  subCollectionCount?: number;
  onDeleted?: () => void;
  /** Say that only this collection is flagged and its descendants go with it (tree). */
  explainRootOnly?: boolean;
}

/** Keyed remount resets the cascade choice; see CollectionFormDialog for why. */
export function DeleteCollectionDialog(props: DeleteCollectionDialogProps) {
  return <DeleteCollectionBody key={`${props.isOpen}-${props.collectionId ?? ''}`} {...props} />;
}

function DeleteCollectionBody({
  isOpen,
  onClose,
  collectionId,
  collectionName,
  subCollectionCount = 0,
  onDeleted,
  explainRootOnly = false,
}: DeleteCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const deleteCollection = useDeleteCollection();

  const hasChildren = subCollectionCount > 0;

  const handleDelete = () => {
    if (!collectionId) return;
    deleteCollection.mutate(collectionId, {
      onSuccess: () => {
        toast.success(t('DELETE.SUCCESS'));
        onDeleted?.();
        onClose();
      },
      onError: () => toast.error(t('DELETE.ERROR')),
    });
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={t('DELETE.TITLE')}>
      <div className="flex items-start gap-3">
        <span className="mt-0.5 text-[var(--color-danger)]" aria-hidden="true">
          <AlertTriangle className="h-5 w-5" />
        </span>
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">{t('DELETE.TITLE')}</h2>
          <p className="mt-1 break-words text-sm text-[var(--color-text-secondary)]">
            {collectionName
              ? t('DELETE.CONFIRM_NAMED', { name: collectionName })
              : t('DELETE.CONFIRM')}
          </p>
        </div>
      </div>

      <div className="mt-4 space-y-3">
        {/* The reassurance users actually need. */}
        <p className="text-sm text-[var(--color-text-secondary)]">{t('DELETE.WARNING')}</p>
        <p className="text-sm text-[var(--color-text-secondary)]">{t('DELETE.RECOVERABLE')}</p>

        {hasChildren && (
          <div className="rounded-md border border-[var(--color-danger)]/40 bg-[var(--color-danger)]/5 p-3">
            <p className="text-sm text-[var(--color-text)]">
              {t('DELETE.HAS_CHILDREN', { count: subCollectionCount })}
            </p>
            {explainRootOnly && (
              <p
                className="mt-1 text-sm text-[var(--color-text-secondary)]"
                data-testid="delete-root-only"
              >
                {t('TREE_TOOLS.DELETE_ROOT_ONLY')}
              </p>
            )}
          </div>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={deleteCollection.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={handleDelete}
          isDisabled={!collectionId || deleteCollection.isPending}
          isPending={deleteCollection.isPending}
          data-testid="delete-collection-confirm"
        >
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
