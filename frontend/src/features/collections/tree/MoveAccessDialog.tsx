/**
 * MoveAccessDialog: the confirmation before a collection is moved.
 *
 * A move changes who can read the subtree, because access flows down from the parent. Before
 * any write, `GET collections/{id}/move-preview?parentId=` says who gains and who loses
 * access. This dialog lists the counts and the first names of each side, and only a press on
 * Move calls the move (`onConfirm`).
 */

import { AlertTriangle } from 'lucide-react';
import { Button, Dialog, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useMovePreview } from '../api';
import type { AccessChange, MovePreview } from '../types';

/** Names shown per side; the rest are summarised by the count. */
export const MOVE_PREVIEW_NAME_LIMIT = 20;

export interface MoveAccessDialogProps {
  isOpen: boolean;
  collectionId: string | null;
  collectionName: string;
  /** The destination parent; null is the top level. */
  parentId: string | null;
  destinationName: string | null;
  isPending?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

function changeName(change: AccessChange, fallback: string): string {
  return change.name ?? fallback;
}

function ChangeList({
  testId,
  heading,
  emptyText,
  side,
}: {
  testId: string;
  heading: string;
  emptyText: string;
  side: MovePreview['gained'];
}) {
  const { t } = useI18n(['collections', 'common']);
  const shown = side.items.slice(0, MOVE_PREVIEW_NAME_LIMIT);
  const hidden = side.count - shown.length;
  return (
    <section data-testid={testId} aria-label={heading}>
      <h3 className="text-sm font-medium text-[var(--color-text)]">
        {heading} ({side.count})
      </h3>
      {side.count === 0 ? (
        <p className="mt-1 text-sm text-[var(--color-text-secondary)]">{emptyText}</p>
      ) : (
        <ul className="mt-1 space-y-0.5 text-sm text-[var(--color-text-secondary)]">
          {shown.map((change) => (
            <li key={`${change.kind}:${change.id}`}>
              {changeName(change, t('TREE_TOOLS.MOVE_UNNAMED'))}
              <span className="ml-1 text-xs">
                ({t(`TREE_TOOLS.PRINCIPAL_${change.kind.toUpperCase()}`)})
              </span>
            </li>
          ))}
          {hidden > 0 && <li>{t('TREE_TOOLS.MOVE_AND_MORE', { count: hidden })}</li>}
        </ul>
      )}
    </section>
  );
}

export function MoveAccessDialog({
  isOpen,
  collectionId,
  collectionName,
  parentId,
  destinationName,
  isPending = false,
  onCancel,
  onConfirm,
}: MoveAccessDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const preview = useMovePreview(collectionId, parentId, { enabled: isOpen });
  const title = t('TREE_TOOLS.MOVE_CONFIRM_TITLE', { name: collectionName });
  const destination = destinationName ?? t('MOVE.TOP_LEVEL');

  return (
    <Dialog isOpen={isOpen} onClose={onCancel} size="md" aria-label={title}>
      <div className="flex items-start gap-3">
        <span className="mt-0.5 text-[var(--color-warning)]" aria-hidden="true">
          <AlertTriangle className="h-5 w-5" />
        </span>
        <div className="min-w-0">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
          <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
            {t('TREE_TOOLS.MOVE_CONFIRM_BODY', { destination })}
          </p>
        </div>
      </div>

      <div className="mt-4 space-y-4" aria-live="polite">
        {preview.isLoading && (
          <div className="flex justify-center py-4" data-testid="move-preview-loading">
            <Spinner />
          </div>
        )}
        {preview.isError && (
          <p
            role="alert"
            className="text-sm text-[var(--color-danger)]"
            data-testid="move-preview-error"
          >
            {t('TREE_TOOLS.MOVE_PREVIEW_ERROR')}
          </p>
        )}
        {preview.data && (
          <>
            <ChangeList
              testId="move-preview-gained"
              heading={t('TREE_TOOLS.MOVE_GAINS')}
              emptyText={t('TREE_TOOLS.MOVE_NO_GAINS')}
              side={preview.data.gained}
            />
            <ChangeList
              testId="move-preview-lost"
              heading={t('TREE_TOOLS.MOVE_LOSES')}
              emptyText={t('TREE_TOOLS.MOVE_NO_LOSSES')}
              side={preview.data.lost}
            />
            {preview.data.tenantWide &&
              preview.data.tenantWide.before !== preview.data.tenantWide.after && (
                <p className="text-sm text-[var(--color-text)]" data-testid="move-preview-tenant">
                  {preview.data.tenantWide.after
                    ? t('TREE_TOOLS.MOVE_TENANT_GAINS')
                    : t('TREE_TOOLS.MOVE_TENANT_LOSES')}
                </p>
              )}
          </>
        )}
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onCancel} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={onConfirm}
          // A move is not offered until the consequences have been read.
          isDisabled={!preview.data || isPending}
          isPending={isPending}
          data-testid="move-access-confirm"
        >
          {t('MOVE.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
