/**
 * ColorSchemaGrid — visual swatch grid for selecting color schema presets.
 */

import { clsx } from 'clsx';
import { Lock, Check } from 'lucide-react';
import { useI18n } from '@/i18n';
import { COLOR_SCHEMA_PRESETS } from '@/config/theme-presets';
import type { ColorSchemaPreset } from '@/config/theme-types';

interface ColorSchemaGridProps {
  selectedId: string;
  onSelect: (id: string) => void;
  /** If set from admin policy, primary dot shows locked color */
  lockedPrimary?: string | null;
}

export function ColorSchemaGrid({ selectedId, onSelect, lockedPrimary }: ColorSchemaGridProps) {
  const { t } = useI18n('settings');

  return (
    <div className="grid grid-cols-4 sm:grid-cols-5 lg:grid-cols-7 gap-3">
      {COLOR_SCHEMA_PRESETS.map((preset) => (
        <ColorSchemaSwatch
          key={preset.id}
          preset={preset}
          isSelected={selectedId === preset.id}
          onSelect={() => onSelect(preset.id)}
          lockedPrimary={lockedPrimary}
          label={t(preset.name)}
        />
      ))}
    </div>
  );
}

function ColorSchemaSwatch({
  preset,
  isSelected,
  onSelect,
  lockedPrimary,
  label,
}: {
  preset: ColorSchemaPreset;
  isSelected: boolean;
  onSelect: () => void;
  lockedPrimary?: string | null;
  label: string;
}) {
  const colors = preset.swatch;
  const primaryColor =
    lockedPrimary && preset.id !== 'default' ? lockedPrimary : colors[0] || 'var(--color-primary)';
  const secondaryColor = colors[1] || 'var(--color-secondary)';
  const accentColor = colors[2] || 'var(--color-accent)';

  return (
    <button
      type="button"
      onClick={onSelect}
      className={clsx(
        'flex flex-col items-center gap-1.5 p-2 rounded-lg border transition-all duration-200',
        isSelected
          ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10'
          : 'border-[var(--surface-border)] hover:border-[var(--surface-border-hover)]'
      )}
      aria-label={label}
      aria-pressed={isSelected}
    >
      <div className="flex gap-1">
        <div className="w-4 h-4 rounded-full relative" style={{ backgroundColor: primaryColor }}>
          {lockedPrimary && preset.id !== 'default' && (
            <Lock className="w-2.5 h-2.5 absolute -top-0.5 -right-0.5 text-text" />
          )}
        </div>
        <div className="w-4 h-4 rounded-full" style={{ backgroundColor: secondaryColor }} />
        <div className="w-4 h-4 rounded-full" style={{ backgroundColor: accentColor }} />
      </div>
      <span className="text-[10px] text-text-secondary truncate max-w-full">{label}</span>
      {isSelected && <Check className="w-3 h-3 text-[var(--color-primary)]" />}
    </button>
  );
}
