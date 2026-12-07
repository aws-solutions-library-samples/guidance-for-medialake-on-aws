import { Fragment } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

export type ConfidenceLevel = 'Very Low' | 'Low' | 'Medium' | 'High' | 'Very High';

export interface ConfidenceFilterProps {
  value?: ConfidenceLevel[];
  onChange?: (value: ConfidenceLevel[]) => void;
  className?: string;
}

const CONFIDENCE_LEVEL_KEYS: Record<ConfidenceLevel, string> = {
  'Very Low': 'CONFIDENCE_LEVELS.VERY_LOW',
  Low: 'CONFIDENCE_LEVELS.LOW',
  Medium: 'CONFIDENCE_LEVELS.MEDIUM',
  High: 'CONFIDENCE_LEVELS.HIGH',
  'Very High': 'CONFIDENCE_LEVELS.VERY_HIGH',
};

export function ConfidenceFilter({ value = [], onChange, className }: ConfidenceFilterProps) {
  const { t } = useI18n(['search', 'common']);
  const options: ConfidenceLevel[] = ['Very Low', 'Low', 'Medium', 'High', 'Very High'];

  const handleSelect = (option: ConfidenceLevel) => {
    if (!onChange) return;

    const isSelected = value.includes(option);
    if (isSelected) {
      onChange(value.filter((v) => v !== option));
    } else {
      onChange([...value, option]);
    }
  };

  const isSelected = (option: ConfidenceLevel) => value.includes(option);

  // Only show divider if BOTH current and next buttons are NOT selected
  const shouldShowDivider = (index: number) => {
    if (index >= options.length - 1) return false;
    const currentSelected = isSelected(options[index]);
    const nextSelected = isSelected(options[index + 1]);
    return !currentSelected && !nextSelected;
  };

  const getButtonMargin = (index: number) => {
    const currentSelected = isSelected(options[index]);
    const nextSelected = index < options.length - 1 && isSelected(options[index + 1]);

    // If current button is selected and next is also selected, overlap them
    if (currentSelected && nextSelected) {
      return '-mr-1'; // Negative margin to create overlap
    }
    return '';
  };

  const getClipPath = (index: number) => {
    const isFirst = index === 0;
    const isLast = index === options.length - 1;
    const prevSelected = index > 0 && isSelected(options[index - 1]);
    const nextSelected = index < options.length - 1 && isSelected(options[index + 1]);

    // Edge buttons get full rounded corners when not connected
    if (isFirst && !nextSelected) {
      return undefined; // Use CSS rounded-l-full
    } else if (isLast && !prevSelected) {
      return undefined; // Use CSS rounded-r-full
    } else if (isFirst && nextSelected) {
      return 'polygon(0% 0%, 100% 0%, 93% 100%, 0% 100%)';
    } else if (isLast && prevSelected) {
      return 'polygon(7% 0%, 100% 0%, 100% 100%, 0% 100%)';
    } else if (prevSelected && nextSelected) {
      return 'polygon(7% 0%, 100% 0%, 93% 100%, 0% 100%)';
    } else if (prevSelected) {
      return 'polygon(7% 0%, 100% 0%, 92% 100%, 0% 100%)';
    } else if (nextSelected) {
      return 'polygon(8% 0%, 100% 0%, 93% 100%, 0% 100%)';
    } else {
      return 'polygon(8% 0%, 100% 0%, 92% 100%, 0% 100%)';
    }
  };

  return (
    <div
      className={clsx(
        'inline-flex items-center rounded-full p-0.5 shadow-sm surface-backdrop border transition-all duration-300',
        'bg-[var(--surface-bg)] border-[var(--surface-border)]',
        className
      )}
      role="group"
      aria-label={t('ACCESSIBILITY.CONFIDENCE_RATING_FILTER')}
    >
      {options.map((option, index) => (
        <Fragment key={option}>
          <button
            onClick={() => handleSelect(option)}
            className={clsx(
              'relative px-2.5 h-7 text-xs font-medium transition-all duration-300 ease-out flex items-center',
              // Rounded corners for edge buttons when not connected
              index === 0 && !isSelected(option) && 'rounded-l-full',
              index === options.length - 1 && !isSelected(option) && 'rounded-r-full',
              // Overlap selected buttons
              getButtonMargin(index),
              isSelected(option)
                ? [
                    'text-text-on-primary scale-105 z-10',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
                  ]
                : [
                    'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
                    // --surface-bg-hover is already mode/theme-aware — no
                    // dark: split needed.
                    'hover:bg-[var(--surface-bg-hover)]',
                    'active:scale-95',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
                  ]
            )}
            role="checkbox"
            aria-checked={isSelected(option)}
            tabIndex={0}
          >
            {isSelected(option) && (
              <span
                className={clsx(
                  'absolute inset-0 bg-gradient-to-br from-primary to-[var(--color-primary-hover)] shadow-lg shadow-primary/30',
                  index === 0 && 'rounded-l-full',
                  index === options.length - 1 && 'rounded-r-full'
                )}
                style={getClipPath(index) ? { clipPath: getClipPath(index) } : undefined}
              />
            )}
            <span className="relative z-10">{t(CONFIDENCE_LEVEL_KEYS[option])}</span>
          </button>

          {shouldShowDivider(index) && (
            <div className="w-px h-4 bg-[var(--surface-border)] opacity-50" aria-hidden="true" />
          )}
        </Fragment>
      ))}
    </div>
  );
}
