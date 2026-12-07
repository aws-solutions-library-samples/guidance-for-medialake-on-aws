/**
 * EditAliasDialog — edit an alias's display name and description.
 *
 * Route editing (passthrough vs routed) is done by deleting and recreating the
 * alias; this dialog covers the common metadata edits.
 */

import { useState } from 'react';
import { Dialog, Button, Input } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useUpdateAlias } from '../api';
import type { Alias } from '../types';

interface EditAliasDialogProps {
  isOpen: boolean;
  onClose: () => void;
  alias: Alias | null;
}

export function EditAliasDialog({ isOpen, onClose, alias }: EditAliasDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const updateAlias = useUpdateAlias();
  const [displayName, setDisplayName] = useState(alias?.displayName ?? '');
  const [description, setDescription] = useState(alias?.description ?? '');

  // Same contract as CreateAliasDialog: say why Save is disabled instead of
  // just disabling it. Whitespace-only counts as empty — the backend rejects it.
  const displayNameMissing = displayName.trim().length === 0;

  const handleSave = () => {
    if (!alias || displayNameMissing) return;
    updateAlias.mutate(
      { id: alias.aliasId, data: { displayName: displayName.trim(), description } },
      { onSuccess: onClose }
    );
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-text">{t('AI_MODELS.ALIASES.EDIT_TITLE')}</h2>
      <div className="space-y-4 mt-4">
        <div>
          <Input
            label={`${t('AI_MODELS.FIELDS.DISPLAY_NAME')} *`}
            value={displayName}
            onChange={setDisplayName}
            isRequired
            isInvalid={displayNameMissing}
            aria-describedby={displayNameMissing ? 'edit-alias-display-name-error' : undefined}
          />
          {displayNameMissing && (
            <p id="edit-alias-display-name-error" className="mt-1 text-xs text-danger" role="alert">
              {t('AI_MODELS.ALIASES.FIELD_REQUIRED', { field: t('AI_MODELS.FIELDS.DISPLAY_NAME') })}
            </p>
          )}
        </div>
        <Input
          label={t('AI_MODELS.FIELDS.DESCRIPTION')}
          value={description}
          onChange={setDescription}
        />
      </div>
      <div className="flex justify-end gap-2 pt-4">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={handleSave}
          isDisabled={displayNameMissing || updateAlias.isPending}
        >
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
