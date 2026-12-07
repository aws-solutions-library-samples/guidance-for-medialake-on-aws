/**
 * Rollback dialog — rollback is an alias repoint: point a
 * stable alias (e.g. "production") at an older published version. The next
 * compile resolves the alias fresh, so the switch is immediate with no redeploy.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, Input, toast } from '@/shared/components/ui/primitives';
import { useSetAlias } from '../api';

interface RollbackDialogProps {
  promptId: string;
  version: number;
  existingAliases: Record<string, number>;
  onClose: () => void;
}

export function RollbackDialog({
  promptId,
  version,
  existingAliases,
  onClose,
}: RollbackDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const setAliasMutation = useSetAlias(promptId);

  const [alias, setAlias] = useState(() => {
    const custom = Object.keys(existingAliases).find((name) => name.toLowerCase() !== 'latest');
    return custom ?? 'production';
  });

  const trimmed = alias.trim();
  const isLatest = trimmed.toLowerCase() === 'latest';
  const isValid = trimmed.length > 0 && !isLatest;

  const handleSubmit = useCallback(() => {
    if (!isValid) return;
    setAliasMutation.mutate(
      { alias: trimmed, version },
      {
        onSuccess: () => {
          toast.success(t('TOAST.ALIAS_SET'));
          onClose();
        },
        onError: () => toast.error(t('TOAST.ALIAS_SET_FAILED')),
      }
    );
  }, [isValid, setAliasMutation, trimmed, version, onClose, t]);

  return (
    <Dialog isOpen onClose={onClose} size="md" aria-label={t('ROLLBACK.TITLE', { version })}>
      <div className="space-y-4">
        <h2 className="text-lg font-semibold text-text">{t('ROLLBACK.TITLE', { version })}</h2>
        <p className="text-sm text-text-secondary">{t('ROLLBACK.DESC', { version })}</p>
        <Input
          label={t('ROLLBACK.ALIAS')}
          value={alias}
          onChange={setAlias}
          placeholder={t('ROLLBACK.ALIAS_PLACEHOLDER')}
          autoFocus
        />
        {isLatest ? (
          <p className="text-xs text-status-error-text">{t('ROLLBACK.LATEST_HINT')}</p>
        ) : null}
        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" onPress={onClose}>
            {t('ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleSubmit}
            isDisabled={!isValid || setAliasMutation.isPending}
            isPending={setAliasMutation.isPending}
          >
            {t('ROLLBACK.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
