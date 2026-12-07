/**
 * BackgroundPresetGrid — thumbnail grid for selecting background presets.
 */

import { clsx } from 'clsx';
import { Check } from 'lucide-react';
import { useI18n } from '@/i18n';
import { BACKGROUND_PRESETS } from '@/config/theme-presets';
import type { VisualMode } from '@/config/theme-types';

interface BackgroundPresetGridProps {
  selectedId: string;
  onSelect: (id: string) => void;
  /**
   * The RESOLVED surface tier of the theme being edited (from the theme's
   * authored surfaceStyle + the user's reduceEffects) — not a user-facing
   * mode. Filters which background presets are compatible.
   */
  surfaceTier: VisualMode;
  /** Hide admin-only presets for regular users */
  showAdminOnly?: boolean;
}

export function BackgroundPresetGrid({
  selectedId,
  onSelect,
  surfaceTier,
  showAdminOnly = false,
}: BackgroundPresetGridProps) {
  const { t } = useI18n('settings');

  const filteredPresets = BACKGROUND_PRESETS.filter((p) => showAdminOnly || !p.adminOnly);

  return (
    <div className="grid grid-cols-3 sm:grid-cols-4 lg:grid-cols-5 gap-3">
      {filteredPresets.map((preset) => {
        const isSupported = preset.supportedModes.includes(surfaceTier);
        const isSelected = selectedId === preset.id;

        return (
          <button
            key={preset.id}
            type="button"
            onClick={() => isSupported && onSelect(preset.id)}
            disabled={!isSupported}
            className={clsx(
              'flex flex-col items-center gap-1.5 p-2 rounded-lg border transition-all duration-200',
              !isSupported && 'opacity-40 cursor-not-allowed',
              isSelected
                ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10'
                : 'border-[var(--surface-border)] hover:border-[var(--surface-border-hover)]'
            )}
            aria-label={t(preset.name)}
            aria-pressed={isSelected}
          >
            <div
              className="w-full aspect-video rounded bg-[var(--surface-bg)] flex items-center justify-center text-[10px] text-text-secondary"
              style={preset.type === 'gradient' ? { background: preset.value } : undefined}
            >
              {preset.type === 'animated' && '✨'}
              {preset.type === 'solid' && '■'}
              {preset.type === 'custom' && '📁'}
            </div>
            <span className="text-[10px] text-text-secondary truncate max-w-full">
              {t(preset.name)}
            </span>
            {isSelected && <Check className="w-3 h-3 text-[var(--color-primary)]" />}
          </button>
        );
      })}
    </div>
  );
}
