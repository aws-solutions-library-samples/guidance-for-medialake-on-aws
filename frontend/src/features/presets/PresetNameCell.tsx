import { useI18n } from '@/i18n';
import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';
import { localizePreset } from '@/features/workflow-canvas/utils/localizedManifestText';

/** The name and description in the reader's language. */
export function PresetNameCell({ preset }: { preset: NodePreset }) {
  const { currentLanguage } = useI18n('workflows');
  const shown = localizePreset(preset, currentLanguage);
  return (
    <div className="min-w-0">
      <div className="truncate font-medium text-text">{shown.name}</div>
      {shown.description && (
        <div className="truncate text-xs text-text-secondary" title={shown.description}>
          {shown.description}
        </div>
      )}
    </div>
  );
}
