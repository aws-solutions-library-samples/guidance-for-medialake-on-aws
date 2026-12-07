import { Timer } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { NodeData } from '../types';
import { stepSettingsSummary } from '../utils/stepSettingsSummary';

/**
 * One mark when a step's settings differ from their defaults or it carries a note
 * The Settings tab's icon, so the mark and the tab it opens match.
 */
export function StepSettingsMarker({ data }: { data: NodeData }) {
  const { t } = useI18n('workflows');
  const { changes, note } = stepSettingsSummary(data, t);
  if (changes.length === 0 && !note) return null;
  const summary =
    changes.length > 0
      ? t('CANVAS.STEP_SETTINGS_CHANGED', { changes: changes.join(', ') })
      : t('CANVAS.STEP_HAS_NOTE');
  const title = note ? `${summary}\n${t('CANVAS.STEP_NOTE', { note })}` : summary;
  return (
    <span
      role="img"
      aria-label={summary}
      title={title}
      data-step-settings-marker=""
      className="mt-px flex-shrink-0 text-[var(--color-text-secondary)]"
    >
      <Timer className="h-4 w-4" aria-hidden />
    </span>
  );
}
