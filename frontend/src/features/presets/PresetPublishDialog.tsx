/**
 * PresetPublishDialog — publish a new immutable platform preset version
 * (platform admin only; the API enforces the capability).
 *
 * The dialog now sends `nodeVersionRange`, `targetNodeVersion` and
 * `partial`. It previously sent only `version` + `configuration`, so every
 * published version silently inherited the pointer's current values for the other
 * three. That is wrong in the case publishing exists for: a new version published
 * because the NODE moved on needs to declare the node version it was authored
 * against and the range it applies to, and a version cannot be edited afterwards —
 * it is immutable, so the mistake is permanent and the only fix is publishing again.
 */

import { useState } from 'react';
import { Button, Checkbox, Dialog, Input, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import { logger } from '@/utils/logger';
import { ApiError } from '@/shared/api';
import { usePublishPresetVersion } from '@/features/workflow-canvas/api/presetHooks';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { PresetConfigEditor } from './PresetConfigEditor';

export interface PresetPublishDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
}

/**
 * Next MINOR of the latest published version, or `1.0.0` for a first publish.
 *
 * A suggestion, not a constraint — the field stays editable because a breaking
 * configuration change is a MAJOR and only the author knows which this is.
 */
function suggestNextVersion(latest: string | null | undefined): string {
  const match = /^(\d+)\.(\d+)\.(\d+)$/.exec(latest ?? '');
  if (!match) return '1.0.0';
  return `${match[1]}.${Number(match[2]) + 1}.0`;
}

export function PresetPublishDialog({ isOpen, onClose, preset }: PresetPublishDialogProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);
  const publishVersion = usePublishPresetVersion(preset.nodeId);

  const [version, setVersion] = useState(suggestNextVersion(preset.latestVersion));
  const [targetNodeVersion, setTargetNodeVersion] = useState(preset.targetNodeVersion);
  const [versionRange, setVersionRange] = useState(preset.nodeVersionRange);
  const [partial, setPartial] = useState(preset.partial);
  const [configuration, setConfiguration] = useState<Record<string, unknown>>(preset.configuration);
  const [configValid, setConfigValid] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async () => {
    setError(null);
    try {
      await publishVersion.mutateAsync({
        presetId: preset.presetId,
        data: {
          version: version.trim(),
          configuration,
          nodeVersionRange: versionRange.trim() || undefined,
          targetNodeVersion: targetNodeVersion.trim() || undefined,
          partial,
        },
      });
      toast.success(t('PRESETS.MANAGEMENT.PUBLISH_SUCCESS', { version: version.trim() }));
      onClose();
    } catch (err) {
      logger.warn('[PresetPublishDialog] Publish failed', { presetId: preset.presetId, err });
      setError(ApiError.isApiError(err) ? err.message : t('PRESETS.SAVE_AS.ERROR'));
    }
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="xl"
      aria-label={t('PRESETS.MANAGEMENT.PUBLISH_TITLE')}
    >
      <div className="flex max-h-[80vh] flex-col gap-4 overflow-y-auto">
        <div className="border-b border-border pb-3">
          <h2 className="text-lg font-semibold text-text">
            {t('PRESETS.MANAGEMENT.PUBLISH_TITLE')}
          </h2>
          <p className="mt-1 text-sm text-text-secondary">{shown.name}</p>
        </div>

        {/* Stated up front, because it is the one thing that cannot be undone. */}
        <p className="text-xs text-text-secondary">{t('PRESETS.MANAGEMENT.PUBLISH_IMMUTABLE')}</p>

        <div className="grid gap-3 sm:grid-cols-2">
          <Input
            label={t('PRESETS.MANAGEMENT.PUBLISH_VERSION_LABEL')}
            value={version}
            onChange={setVersion}
            isRequired
          />
          <Input
            label={t('PRESETS.MANAGEMENT.PUBLISH_TARGET_NODE_LABEL')}
            value={targetNodeVersion}
            onChange={setTargetNodeVersion}
            placeholder={preset.targetNodeVersion}
          />
        </div>

        <div className="flex flex-col gap-1">
          <Input
            label={t('PRESETS.MANAGEMENT.VERSION_RANGE_LABEL')}
            value={versionRange}
            onChange={setVersionRange}
            placeholder={`^${targetNodeVersion || preset.targetNodeVersion}`}
          />
          <p className="text-xs text-text-secondary">
            {t('PRESETS.MANAGEMENT.VERSION_RANGE_HINT', {
              target: targetNodeVersion || preset.targetNodeVersion,
            })}
          </p>
        </div>

        <div className="flex flex-col gap-1">
          <Checkbox isSelected={partial} onChange={setPartial}>
            {t('PRESETS.SAVE_AS.PARTIAL_LABEL')}
          </Checkbox>
          <p className="pl-6 text-xs text-text-secondary">{t('PRESETS.SAVE_AS.PARTIAL_HINT')}</p>
        </div>

        <PresetConfigEditor
          nodeId={preset.nodeId}
          targetNodeVersion={targetNodeVersion || preset.targetNodeVersion}
          value={configuration}
          onChange={setConfiguration}
          onValidityChange={setConfigValid}
        />

        {error && (
          <p className="text-sm text-danger" role="alert">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={publishVersion.isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={() => void handleSubmit()}
            isDisabled={publishVersion.isPending || version.trim().length === 0 || !configValid}
          >
            {t('PRESETS.MANAGEMENT.PUBLISH_SUBMIT')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default PresetPublishDialog;
