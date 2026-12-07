/**
 * PresetEditDialog — edit a mutable tenant preset.
 *
 * Two changes from the first version, both of which were doing real damage:
 *
 * 1. **The configuration is edited against the node's schema**, not as a JSON
 *    textarea. See `PresetConfigEditor` for why, and for the escape hatch.
 * 2. **The 409 conflict prompt now actually reloads.** It offered a "Reload" button
 *    that only closed the dialog — so the next open re-rendered React Query's
 *    cached preset at the SAME stale revision, and the very next save conflicted
 *    again. The prompt now invalidates the preset and reseeds the form from the
 *    fresh record, which is what "reload" was always claiming to do.
 *
 * `nodeVersionRange` is editable here (and only here): widening a preset's
 * applicability is a deliberate act with real consequences — a range of `*` claims
 * validity against future MAJOR node versions whose schema may be incompatible.
 */

import { useCallback, useState } from 'react';
import { Button, Dialog, Input, Spinner, TextArea, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { usePreset, useUpdatePreset } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { PresetConfigEditor } from './PresetConfigEditor';

export interface PresetEditDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
}

export function PresetEditDialog({ isOpen, onClose, preset }: PresetEditDialogProps) {
  const { t } = useI18n(['workflows', 'common']);
  const updatePreset = useUpdatePreset(preset.nodeId);
  // The authoritative record. The row handed in seeds the form instantly; this is
  // what the conflict path refetches.
  const fresh = usePreset(preset.nodeId, preset.presetId);
  const current = fresh.data ?? preset;

  const [formKey, setFormKey] = useState(0);
  const [name, setName] = useState(preset.name);
  const [description, setDescription] = useState(preset.description);
  const [tags, setTags] = useState(preset.tags.join(', '));
  const [versionRange, setVersionRange] = useState(preset.nodeVersionRange);
  const [configuration, setConfiguration] = useState<Record<string, unknown>>(preset.configuration);
  const [configValid, setConfigValid] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [conflict, setConflict] = useState(false);
  const [reloading, setReloading] = useState(false);

  /** Reseed every field from a record — used by the conflict reload. */
  const seedFrom = useCallback((record: NodePreset) => {
    setName(record.name);
    setDescription(record.description);
    setTags(record.tags.join(', '));
    setVersionRange(record.nodeVersionRange);
    setConfiguration(record.configuration);
    // Remounts PresetConfigEditor: it seeds its form ONCE per mount on purpose (so
    // it does not fight typing), which means a reseed has to be a new instance.
    setFormKey((key) => key + 1);
  }, []);

  /**
   * Reload the preset and reseed the form from it.
   *
   * Awaits the refetch here rather than reacting to it in an effect: the reseed is
   * the direct consequence of a click, and doing it in an effect would be a
   * synchronous setState during commit (a cascading render, which the lint rule
   * correctly rejects).
   */
  const handleReload = async () => {
    setReloading(true);
    try {
      const result = await fresh.refetch();
      if (result?.data) {
        seedFrom(result.data);
        setConflict(false);
        setError(null);
      } else {
        // The reload itself failed. Staying on the conflict prompt is the honest
        // outcome — the alternative is a form seeded from the same stale revision
        // that just conflicted.
        setError(t('PRESETS.MANAGEMENT.DETAIL_ERROR'));
      }
    } finally {
      setReloading(false);
    }
  };

  const handleSubmit = async () => {
    setError(null);
    setFieldErrors({});

    try {
      await updatePreset.mutateAsync({
        presetId: preset.presetId,
        data: {
          name: name.trim(),
          description: description.trim(),
          nodeVersionRange: versionRange.trim() || undefined,
          tags: tags
            .split(',')
            .map((tag) => tag.trim())
            .filter(Boolean),
          configuration,
          // Send the revision the form was SEEDED at, not the row's original: after
          // a conflict reload they differ, and sending the stale one would conflict
          // forever.
          expectedRevision: current.revision,
        },
      });
      toast.success(t('PRESETS.MANAGEMENT.EDIT_SUCCESS'));
      onClose();
    } catch (err) {
      logger.warn('[PresetEditDialog] Update failed', { presetId: preset.presetId, err });
      if (ApiError.isApiError(err)) {
        if (err.status === 409) {
          setConflict(true);
          return;
        }
        const details = err.details;
        if (Array.isArray(details)) {
          const mapped: Record<string, string> = {};
          for (const detail of details as Array<{ field?: string; message?: string }>) {
            if (detail.field && detail.message) mapped[detail.field] = detail.message;
          }
          if (Object.keys(mapped).length > 0) {
            setFieldErrors(mapped);
            setError(t('PRESETS.SAVE_AS.VALIDATION_ERROR'));
            return;
          }
        }
        setError(err.message);
        return;
      }
      setError(t('PRESETS.SAVE_AS.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      aria-label={t('PRESETS.MANAGEMENT.EDIT_TITLE')}
    >
      <div className="flex max-h-[80vh] flex-col gap-4 overflow-y-auto">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">{t('PRESETS.MANAGEMENT.EDIT_TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">
            {current.nodeId} · {t('PRESETS.PROVENANCE.REVISION', { revision: current.revision })}
          </p>
        </div>

        {conflict ? (
          <div className="flex flex-col gap-3" role="alert" data-testid="preset-edit-conflict">
            <h3 className="font-medium text-text">{t('PRESETS.MANAGEMENT.CONFLICT_TITLE')}</h3>
            <p className="text-sm text-text-secondary">
              {t('PRESETS.MANAGEMENT.CONFLICT_MESSAGE')}
            </p>
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onPress={onClose} isDisabled={reloading}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button variant="primary" onPress={() => void handleReload()} isDisabled={reloading}>
                {reloading ? (
                  <Spinner size="sm" label={t('PRESETS.MANAGEMENT.CONFLICT_RELOAD')} />
                ) : (
                  t('PRESETS.MANAGEMENT.CONFLICT_RELOAD')
                )}
              </Button>
            </div>
          </div>
        ) : (
          <>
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
            <Input label={t('PRESETS.SAVE_AS.TAGS_LABEL')} value={tags} onChange={setTags} />
            <div className="flex flex-col gap-1">
              <Input
                label={t('PRESETS.MANAGEMENT.VERSION_RANGE_LABEL')}
                value={versionRange}
                onChange={setVersionRange}
                placeholder={`^${current.targetNodeVersion}`}
              />
              <p className="text-xs text-text-secondary">
                {t('PRESETS.MANAGEMENT.VERSION_RANGE_HINT', {
                  target: current.targetNodeVersion,
                })}
              </p>
            </div>

            <PresetConfigEditor
              key={formKey}
              nodeId={current.nodeId}
              targetNodeVersion={current.targetNodeVersion}
              value={configuration}
              onChange={setConfiguration}
              onValidityChange={setConfigValid}
            />

            {Object.keys(fieldErrors).length > 0 && (
              <ul className="list-disc pl-5 text-sm text-danger" role="alert">
                {Object.entries(fieldErrors).map(([field, message]) => (
                  <li key={field}>
                    <span className="font-mono">{field}</span>: {message}
                  </li>
                ))}
              </ul>
            )}
            {error && Object.keys(fieldErrors).length === 0 && (
              <p className="text-sm text-danger" role="alert">
                {error}
              </p>
            )}

            <div className="flex justify-end gap-2 border-t border-border pt-3">
              <Button variant="ghost" onPress={onClose} isDisabled={updatePreset.isPending}>
                {t('common:ACTIONS.CANCEL')}
              </Button>
              <Button
                variant="primary"
                onPress={() => void handleSubmit()}
                isDisabled={updatePreset.isPending || name.trim().length === 0 || !configValid}
              >
                {t('PRESETS.MANAGEMENT.EDIT_SUBMIT')}
              </Button>
            </div>
          </>
        )}
      </div>
    </Dialog>
  );
}

export default PresetEditDialog;
