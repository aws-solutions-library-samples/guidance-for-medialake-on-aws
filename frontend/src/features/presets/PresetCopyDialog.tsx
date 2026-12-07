/**
 * PresetCopyDialog — copy a shared preset into a tenant preset, with a name.
 *
 * Copy used to POST an empty body, so the API's default name applied — every copy
 * of "Web proxy 720p" was called "Web proxy 720p (copy)" or the same name again,
 * depending on the plane. The point of copying is to diverge from the shared
 * preset, and the copy is immediately indistinguishable from its source in the
 * library list, which is where people look for it afterwards.
 */

import { useState } from 'react';
import { Button, Dialog, Input, TextArea, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useCopyPresetToTenant } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

export interface PresetCopyDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
  onCopied?: (copy: NodePreset) => void;
}

export function PresetCopyDialog({ isOpen, onClose, preset, onCopied }: PresetCopyDialogProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);
  const copyPreset = useCopyPresetToTenant(preset.nodeId);

  const [name, setName] = useState(t('PRESETS.MANAGEMENT.COPY_DEFAULT_NAME', { name: shown.name }));
  const [description, setDescription] = useState(preset.description);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async () => {
    setError(null);
    try {
      const copy = await copyPreset.mutateAsync({
        presetId: preset.presetId,
        data: { name: name.trim(), description: description.trim() },
      });
      toast.success(t('PRESETS.MANAGEMENT.COPY_SUCCESS'));
      onCopied?.(copy);
      onClose();
    } catch (err) {
      logger.warn('[PresetCopyDialog] Copy failed', { presetId: preset.presetId, err });
      // 409 is the interesting one: a tenant preset with that name already exists,
      // and the message names it — so the user can rename rather than guess.
      setError(ApiError.isApiError(err) ? err.message : t('PRESETS.SAVE_AS.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('PRESETS.MANAGEMENT.COPY_TITLE')}
    >
      <div className="flex flex-col gap-4">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">{t('PRESETS.MANAGEMENT.COPY_TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">
            {t('PRESETS.MANAGEMENT.COPY_DESCRIPTION', { name: shown.name })}
          </p>
        </div>

        <Input
          label={t('PRESETS.SAVE_AS.NAME_LABEL')}
          value={name}
          onChange={setName}
          isRequired
          maxLength={100}
        />
        <TextArea
          label={t('PRESETS.SAVE_AS.DESCRIPTION_LABEL')}
          value={description}
          onChange={setDescription}
          rows={2}
        />

        {error && (
          <p className="text-sm text-danger" role="alert">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={copyPreset.isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => void handleSubmit()}
            isDisabled={copyPreset.isPending || name.trim().length === 0}
          >
            {t('PRESETS.MANAGEMENT.COPY_SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default PresetCopyDialog;
