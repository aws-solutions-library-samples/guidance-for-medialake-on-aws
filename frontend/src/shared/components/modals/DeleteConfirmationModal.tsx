/**
 * Delete Confirmation Modal
 *
 * A confirmation modal for delete operations using the RAC Dialog wrapper.
 * Matches the styling of UploadModal for visual consistency.
 */

import { Button } from '@/config/design-system';
import { Dialog } from '@/shared/components/ui/primitives';
import { Spinner } from '@/shared/components/ui/primitives';
import { clsx } from 'clsx';
import { AlertTriangle, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';

interface DeleteConfirmationModalProps {
  /** Whether the modal is open */
  isOpen: boolean;
  /** Callback when modal is closed (cancel action) */
  onClose: () => void;
  /** Callback when delete is confirmed */
  onConfirm: () => void;
  /** Whether the delete operation is in progress */
  isDeleting?: boolean;
  /** Title of the modal (default: "Delete Asset") */
  title?: string;
  /** Name of the item being deleted (shown in description) */
  itemName?: string;
  /** Custom description (overrides default) */
  description?: string;
  /** Type of item being deleted (default: "asset") */
  itemType?: string;
}

/**
 * DeleteConfirmationModal - Confirmation dialog for delete operations.
 *
 * Features:
 * - Themed surface styling via Dialog wrapper
 * - Warning icon with danger color
 * - Clear destructive action indication
 * - Loading state during deletion
 * - Full keyboard accessibility (RAC)
 * - Dark/light theme support
 *
 * @example
 * ```tsx
 * <DeleteConfirmationModal
 *   isOpen={isDeleteModalOpen}
 *   onClose={() => setIsDeleteModalOpen(false)}
 *   onConfirm={handleDeleteConfirm}
 *   itemName="summer-vacation-2024.mp4"
 *   isDeleting={isDeleting}
 * />
 * ```
 */
export function DeleteConfirmationModal({
  isOpen,
  onClose,
  onConfirm,
  isDeleting = false,
  title,
  itemName,
  description,
  itemType = 'asset',
}: DeleteConfirmationModalProps) {
  const { t } = useI18n(['common']);

  const handleConfirm = () => {
    onConfirm();
  };

  const finalTitle = title ?? t('CONFIRMATION.DELETE_TITLE');

  const defaultDescription = itemName
    ? t('CONFIRMATION.DELETE_MESSAGE')
    : t('CONFIRMATION.DELETE_MESSAGE');

  const finalDescription = description ?? defaultDescription;

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="sm">
      {/* Header */}
      <div className="flex items-center gap-3 mb-4">
        <div className="p-2 rounded-xl bg-danger/10 text-danger">
          <AlertTriangle className="w-5 h-5" />
        </div>
        <h2 className="text-xl font-semibold text-text">{finalTitle}</h2>
      </div>

      {/* Body */}
      <div className="mb-6">
        <p className="text-sm leading-relaxed text-text-secondary">{finalDescription}</p>

        {/* Warning callout */}
        <div
          className={clsx(
            'mt-4 p-3 rounded-xl border',
            // --color-danger is mode-aware; the dark: split double-encoded
            // the mode (and dark:text-danger-400 referenced a shade that
            // does not exist in the theme palette — dead class).
            'bg-danger/10 border-danger/25'
          )}
        >
          <p className={clsx('text-xs', 'text-danger')}>
            {t('CONFIRMATION.DELETE_WARNING', { itemType })}
          </p>
        </div>
      </div>

      {/* Footer */}
      <div className="flex justify-end gap-2 pt-4">
        <Button
          variant="ghost"
          onPress={onClose}
          isDisabled={isDeleting}
          className="text-text-secondary hover:text-text"
        >
          {t('ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="danger"
          onPress={handleConfirm}
          isDisabled={isDeleting}
          className={clsx('font-medium', 'shadow-lg shadow-danger/25')}
        >
          {isDeleting ? (
            <>
              <Spinner size="sm" />
              {t('STATUS.PROCESSING')}
            </>
          ) : (
            <>
              <Trash2 className="w-4 h-4" />
              {t('ACTIONS.DELETE')}
            </>
          )}
        </Button>
      </div>
    </Dialog>
  );
}
