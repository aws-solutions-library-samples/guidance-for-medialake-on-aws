/**
 * SaveAsPresetDialog — "Save as preset".
 *
 * Collects name/description/tags + partial choice and submits the
 * instance's current configuration to the tenant authoring API
 * (`POST /nodes/{nodeId}/presets/from-instance`). API validation errors
 * render field-level in the dialog; nothing is saved on failure. On
 * success the saved-from instance gains the preset's provenance fields.
 */

import { useState } from 'react';
import { Dialog, Button, Input, TextArea, Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { useSaveAsPreset } from '../../api/presetHooks';
import { provenanceFromPreset, type PresetProvenance } from '../../api/presetTypes';

export interface SaveAsPresetDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** The node definition id (catalog node type). */
  nodeId: string;
  /** The instance's pinned node version. */
  nodeVersion: string;
  /** The instance's current configuration values. */
  configuration: Record<string, unknown>;
  /** Sensible pre-fill for the preset name (e.g. the node label). */
  defaultName?: string;
  /** Called on success so the instance records the new provenance. */
  onSaved?: (provenance: PresetProvenance) => void;
}

export function SaveAsPresetDialog({
  isOpen,
  onClose,
  nodeId,
  nodeVersion,
  configuration,
  defaultName = '',
  onSaved,
}: SaveAsPresetDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const saveAsPreset = useSaveAsPreset(nodeId);

  const [name, setName] = useState(defaultName);
  const [description, setDescription] = useState('');
  const [tags, setTags] = useState('');
  const [partial, setPartial] = useState(false);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [formError, setFormError] = useState<string | null>(null);

  const resetAndClose = () => {
    setFieldErrors({});
    setFormError(null);
    onClose();
  };

  const handleSubmit = async () => {
    setFieldErrors({});
    setFormError(null);

    try {
      const preset = await saveAsPreset.mutateAsync({
        name: name.trim(),
        description: description.trim(),
        configuration,
        targetNodeVersion: nodeVersion,
        partial,
        tags: tags
          .split(',')
          .map((tag) => tag.trim())
          .filter(Boolean),
      });

      logger.info('[SaveAsPresetDialog] Preset saved', {
        nodeId,
        presetId: preset.presetId,
      });
      onSaved?.(provenanceFromPreset(preset));
      resetAndClose();
    } catch (error) {
      logger.warn('[SaveAsPresetDialog] Save failed', { nodeId, error });
      if (ApiError.isApiError(error)) {
        // 422 configSchema validation → field-level errors from the API
        // (the backend emits error.details as a list of {field, message}).
        const details = error.details;
        if (Array.isArray(details)) {
          const mapped: Record<string, string> = {};
          for (const d of details as Array<{ field?: string; message?: string }>) {
            if (d.field && d.message) mapped[d.field] = d.message;
          }
          setFieldErrors(mapped);
          setFormError(t('PRESETS.SAVE_AS.VALIDATION_ERROR'));
          return;
        }
        setFormError(error.message);
        return;
      }
      setFormError(t('PRESETS.SAVE_AS.ERROR'));
    }
  };

  const isSaving = saveAsPreset.isPending;

  return (
    <Dialog
      isOpen={isOpen}
      onClose={resetAndClose}
      size="md"
      aria-label={t('PRESETS.SAVE_AS.TITLE')}
    >
      <div className="flex flex-col gap-4">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-[var(--color-text)]">
            {t('PRESETS.SAVE_AS.TITLE')}
          </h2>
          <p className="mt-1 text-sm text-[var(--color-text-secondary)]">
            {t('PRESETS.SAVE_AS.DESCRIPTION')}
          </p>
        </div>

        <Input
          label={t('PRESETS.SAVE_AS.NAME_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.NAME_PLACEHOLDER')}
          value={name}
          onChange={setName}
          isRequired
          maxLength={100}
        />

        <TextArea
          label={t('PRESETS.SAVE_AS.DESCRIPTION_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.DESCRIPTION_PLACEHOLDER')}
          value={description}
          onChange={setDescription}
          rows={3}
        />

        <Input
          label={t('PRESETS.SAVE_AS.TAGS_LABEL')}
          placeholder={t('PRESETS.SAVE_AS.TAGS_PLACEHOLDER')}
          value={tags}
          onChange={setTags}
        />

        <div className="flex flex-col gap-1">
          <Checkbox isSelected={partial} onChange={setPartial}>
            {t('PRESETS.SAVE_AS.PARTIAL_LABEL')}
          </Checkbox>
          <p className="text-xs text-[var(--color-text-secondary)] pl-6">
            {t('PRESETS.SAVE_AS.PARTIAL_HINT')}
          </p>
        </div>

        {Object.entries(fieldErrors).length > 0 && (
          <ul className="text-sm text-danger list-disc pl-5" role="alert">
            {Object.entries(fieldErrors).map(([field, message]) => (
              <li key={field}>
                <span className="font-mono">{field}</span>: {message}
              </li>
            ))}
          </ul>
        )}
        {formError && Object.entries(fieldErrors).length === 0 && (
          <p className="text-sm text-danger" role="alert">
            {formError}
          </p>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={resetAndClose} isDisabled={isSaving}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => void handleSubmit()}
            isDisabled={isSaving || name.trim().length === 0}
          >
            {isSaving ? t('PRESETS.SAVE_AS.SAVING') : t('PRESETS.SAVE_AS.SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default SaveAsPresetDialog;
