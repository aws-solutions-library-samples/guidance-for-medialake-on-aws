/**
 * DeleteCollectionDialog — soft-delete, with an explicit choice about children.
 *
 * Two behaviours of the API drive this dialog, and both are deliberate:
 *
 * 1. **A parent with sub-collections is refused** (`400 HAS_CHILDREN`) unless
 *    `cascade=true`. Cascading destroys more than the user pointed at, so it must
 *    be chosen, not defaulted. When the collection has children the dialog says
 *    how many and requires the checkbox before the button enables.
 * 2. **Assets are never deleted.** Removing a collection removes grouping, not
 *    media. Users reliably fear the opposite, so the copy says so outright.
 *
 * The delete is a soft delete with a recovery window, which the dialog also
 * states — it changes how alarming the action reads.
 */

import { useState } from 'react';
import { AlertTriangle } from 'lucide-react';
import { Button, Checkbox, Dialog, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useDeleteCollectionWithCascade } from '../api';

export interface DeleteCollectionDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
  /** Drives the cascade prompt; 0 means a plain delete is enough. */
  subCollectionCount?: number;
  onDeleted?: () => void;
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
}: DeleteCollectionDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const deleteCollection = useDeleteCollectionWithCascade();
  const [cascade, setCascade] = useState(false);

  const hasChildren = subCollectionCount > 0;

  // With children, cascade is REQUIRED — without it the API refuses, so enabling
  // the button would just produce an error the user cannot act on.
  const canDelete = !hasChildren || cascade;

  const handleDelete = () => {
    if (!collectionId || !canDelete) return;
    deleteCollection.mutate(
      { collectionId, cascade: hasChildren ? true : cascade },
      {
        onSuccess: () => {
          toast.success(t('DELETE.SUCCESS'));
          onDeleted?.();
          onClose();
        },
        onError: () => toast.error(t('DELETE.ERROR')),
      }
    );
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
            <div className="mt-2">
              <Checkbox
                isSelected={cascade}
                onChange={setCascade}
                data-testid="delete-cascade-checkbox"
              >
                {t('DELETE.CASCADE_CONFIRM', { count: subCollectionCount })}
              </Checkbox>
            </div>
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
          isDisabled={!canDelete || deleteCollection.isPending}
          isPending={deleteCollection.isPending}
          data-testid="delete-collection-confirm"
        >
          {t('common:ACTIONS.DELETE')}
        </Button>
      </div>
    </Dialog>
  );
}
