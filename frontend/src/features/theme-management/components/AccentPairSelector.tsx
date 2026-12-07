/**
 * AccentPairSelector — grid of accent color pair swatches + "None" option.
 */

import { clsx } from 'clsx';
import { Check } from 'lucide-react';
import { useI18n } from '@/i18n';
import { ACCENT_PAIR_PRESETS } from '@/config/theme-presets';

interface AccentPairSelectorProps {
  selectedId: string;
  onSelect: (id: string) => void;
}

export function AccentPairSelector({ selectedId, onSelect }: AccentPairSelectorProps) {
  const { t } = useI18n('settings');

  return (
    <div className="grid grid-cols-4 sm:grid-cols-5 lg:grid-cols-8 gap-3">
      {/* None option */}
      <button
        type="button"
        onClick={() => onSelect('')}
        className={clsx(
          'flex flex-col items-center gap-1.5 p-2 rounded-lg border transition-all duration-200',
          selectedId === ''
            ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10'
            : 'border-[var(--surface-border)] hover:border-[var(--surface-border-hover)]'
        )}
        aria-label={t('THEME_EDITOR.ACCENT_NONE')}
        aria-pressed={selectedId === ''}
      >
        <div className="flex gap-1">
          <div className="w-4 h-4 rounded-full border border-[var(--surface-border)] bg-[var(--surface-bg)]" />
          <div className="w-4 h-4 rounded-full border border-[var(--surface-border)] bg-[var(--surface-bg)]" />
        </div>
        <span className="text-[10px] text-text-secondary">{t('THEME_EDITOR.ACCENT_NONE')}</span>
        {selectedId === '' && <Check className="w-3 h-3 text-[var(--color-primary)]" />}
      </button>

      {/* Accent pair options */}
      {ACCENT_PAIR_PRESETS.map((pair) => {
        const isSelected = selectedId === pair.id;
        return (
          <button
            key={pair.id}
            type="button"
            onClick={() => onSelect(pair.id)}
            className={clsx(
              'flex flex-col items-center gap-1.5 p-2 rounded-lg border transition-all duration-200',
              isSelected
                ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10'
                : 'border-[var(--surface-border)] hover:border-[var(--surface-border-hover)]'
            )}
            aria-label={t(pair.name)}
            aria-pressed={isSelected}
          >
            <div className="flex gap-1">
              <div className="w-4 h-4 rounded-full" style={{ backgroundColor: pair.primary }} />
              <div className="w-4 h-4 rounded-full" style={{ backgroundColor: pair.complement }} />
            </div>
            <span className="text-[10px] text-text-secondary truncate max-w-full">
              {t(pair.name)}
            </span>
            {isSelected && <Check className="w-3 h-3 text-[var(--color-primary)]" />}
          </button>
        );
      })}
    </div>
  );
}
