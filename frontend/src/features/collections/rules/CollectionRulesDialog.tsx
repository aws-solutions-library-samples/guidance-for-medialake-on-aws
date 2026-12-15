/** CollectionRulesDialog: the rules panel in a dialog (the collection page and card actions). */

import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { RulesPanel } from './RulesPanel';

export interface CollectionRulesDialogProps {
  isOpen: boolean;
  onClose: () => void;
  collectionId: string | null;
  collectionName?: string;
}

export function CollectionRulesDialog({
  isOpen,
  onClose,
  collectionId,
  collectionName,
}: CollectionRulesDialogProps) {
  const { t } = useI18n(['collections', 'common']);
  const title = collectionName
    ? t('SMART.TITLE_NAMED', { name: collectionName })
    : t('SMART.RULES');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <div className="mt-4">
        {isOpen && collectionId && <RulesPanel collectionId={collectionId} />}
      </div>
      <div className="flex justify-end pt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CLOSE')}
        </Button>
      </div>
    </Dialog>
  );
}
