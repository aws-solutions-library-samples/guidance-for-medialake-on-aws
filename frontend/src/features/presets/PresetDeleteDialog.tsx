/**
 * PresetDeleteDialog — confirm tenant preset deletion.
 *
 * Warns that existing pipeline instances keep their configuration
 * (snapshot semantics — nothing breaks) and lose only the provenance
 * link's resolvability.
 *
 * The usage count is INFORMATIONAL, never a gate. A preset delete is a
 * tombstone, so no pipeline breaks and there is nothing to refuse — but "12 pipelines
 * were built from this" changes whether a person wants to go ahead, and that is worth
 * knowing before the click rather than after it.
 */

import { Dialog, Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { usePresetUsage } from './usePresetUsage';

export interface PresetDeleteDialogProps {
  isOpen: boolean;
  onClose: () => void;
  preset: NodePreset;
  onConfirm: () => void;
  /** Disables both buttons while the delete is in flight. */
  isPending?: boolean;
}

export function PresetDeleteDialog({
  isOpen,
  onClose,
  preset,
  onConfirm,
  isPending = false,
}: PresetDeleteDialogProps) {
  const { t, currentLanguage } = useI18n(['workflows', 'common']);
  // Shown text in the reader's language; edits and requests use `preset` itself.
  const shown = localizePreset(preset, currentLanguage);
  const usage = usePresetUsage(preset, isOpen);

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="sm"
      aria-label={t('PRESETS.MANAGEMENT.DELETE_TITLE')}
    >
      <div className="flex flex-col gap-4">
        <h2 className="text-lg font-semibold text-[var(--color-text)]">
          {t('PRESETS.MANAGEMENT.DELETE_TITLE')}
        </h2>
        <p className="text-sm text-[var(--color-text-secondary)]">
          {t('PRESETS.MANAGEMENT.DELETE_MESSAGE', { name: shown.name })}
        </p>
        {/* Silent while loading and on failure. A count is a nicety; guessing at one is
            not, and "0 pipelines use this" is the single most reassuring thing this
            dialog could say wrongly. */}
        {!usage.isLoading && !usage.isError && usage.count > 0 && (
          <p className="text-sm text-[var(--color-text)]" data-testid="preset-delete-usage">
            {t(
              usage.atLeast
                ? 'PRESETS.MANAGEMENT.DELETE_USAGE_AT_LEAST'
                : 'PRESETS.MANAGEMENT.DELETE_USAGE',
              { count: usage.count }
            )}
          </p>
        )}
        <div className="flex justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          {/* Disabled while pending: the confirm used to stay live, so a double
              click fired a second DELETE against a preset that was already a
              tombstone and surfaced a spurious error toast. */}
          <Button variant="danger" onPress={onConfirm} isDisabled={isPending}>
            {t('PRESETS.MANAGEMENT.DELETE_CONFIRM')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export default PresetDeleteDialog;
