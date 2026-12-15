/**
 * ReassignDialog: give an orphaned collection to a user or a team.
 *
 * The people come from `GET collections/shareable-principals` (through `PrincipalPicker`),
 * which needs no directory permission. The tenant is not offered: it is what makes a
 * collection an orphan.
 */

import { useState } from 'react';
import { Button, Dialog, Segment, SegmentedGroup, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { PrincipalPicker, type PrincipalSelection } from '../../components/PrincipalPicker';
import { useReassignCollection } from '../../api';

type NewOwnerKind = 'user' | 'team';

export interface ReassignDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
}

/** Keyed remount resets the choice each time the dialog opens for a collection. */
export function ReassignDialog(props: ReassignDialogProps) {
  return <ReassignBody key={`${props.isOpen}-${props.collectionId ?? ''}`} {...props} />;
}

function ReassignBody({ isOpen, onClose, collectionId, collectionName }: ReassignDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const reassign = useReassignCollection();
  const [kind, setKind] = useState<NewOwnerKind>('user');
  const [selection, setSelection] = useState<PrincipalSelection | null>(null);

  const submit = () => {
    if (!collectionId || !selection) return;
    reassign.mutate(
      { collectionId, data: { owner: { kind: selection.type, id: selection.id } } },
      {
        onSuccess: () => {
          toast.success(t('ORPHANS.REASSIGN.SUCCESS', { owner: selection.label }));
          onClose();
        },
        onError: () => toast.error(t('ORPHANS.REASSIGN.ERROR')),
      }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={t('ORPHANS.REASSIGN.TITLE')}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">
        {t('ORPHANS.REASSIGN.TITLE')}
      </h2>
      <p className="mt-1 break-words text-sm text-[var(--color-text-secondary)]">
        {collectionName
          ? t('ORPHANS.REASSIGN.DESCRIPTION_NAMED', { name: collectionName })
          : t('ORPHANS.REASSIGN.DESCRIPTION')}
      </p>

      <div className="mt-4 space-y-3">
        <SegmentedGroup
          aria-label={t('ORPHANS.REASSIGN.KIND_LABEL')}
          value={kind}
          onChange={(value) => {
            setKind(value as NewOwnerKind);
            setSelection(null);
          }}
        >
          <Segment value="user" className="px-3 py-1 text-sm">
            {t('ORPHANS.REASSIGN.KIND_USER')}
          </Segment>
          <Segment value="team" className="px-3 py-1 text-sm">
            {t('ORPHANS.REASSIGN.KIND_TEAM')}
          </Segment>
        </SegmentedGroup>

        <PrincipalPicker
          principalType={kind}
          value={selection?.id ?? ''}
          onChange={setSelection}
          isDisabled={reassign.isPending}
        />
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={reassign.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={submit}
          isDisabled={!collectionId || !selection}
          isPending={reassign.isPending}
          data-testid="reassign-confirm"
        >
          {t('ORPHANS.REASSIGN.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
