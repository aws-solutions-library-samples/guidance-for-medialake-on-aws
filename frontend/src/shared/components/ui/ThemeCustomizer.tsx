import { motion } from 'framer-motion';
import { RefreshCw as ArrowPathIcon, Palette as SwatchIcon } from 'lucide-react';
import { useActiveThemeId, useColorMode } from '@/stores/themeStore';
import { themes, type ThemeName } from '@/config/themes';
import { CustomizableColorKey, colorPresets } from '@/config/themes';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';

interface ColorOptionConfig {
  key: CustomizableColorKey;
  labelKey: string;
  descriptionKey: string;
}

const colorOptions: ColorOptionConfig[] = [
  {
    key: 'primary',
    labelKey: 'common:THEME_CUSTOMIZER.PRIMARY_COLOR',
    descriptionKey: 'common:THEME_CUSTOMIZER.PRIMARY_COLOR_DESC',
  },
  {
    key: 'secondary',
    labelKey: 'common:THEME_CUSTOMIZER.SECONDARY_COLOR',
    descriptionKey: 'common:THEME_CUSTOMIZER.SECONDARY_COLOR_DESC',
  },
  {
    key: 'accent',
    labelKey: 'common:THEME_CUSTOMIZER.ACCENT_COLOR',
    descriptionKey: 'common:THEME_CUSTOMIZER.ACCENT_COLOR_DESC',
  },
  {
    key: 'cardFill',
    labelKey: 'common:THEME_CUSTOMIZER.CARD_BACKGROUND',
    descriptionKey: 'common:THEME_CUSTOMIZER.CARD_BACKGROUND_DESC',
  },
  {
    key: 'cardBorder',
    labelKey: 'common:THEME_CUSTOMIZER.CARD_BORDER',
    descriptionKey: 'common:THEME_CUSTOMIZER.CARD_BORDER_DESC',
  },
  {
    key: 'surfaceTint',
    labelKey: 'common:THEME_CUSTOMIZER.SURFACE_TINT',
    descriptionKey: 'common:THEME_CUSTOMIZER.SURFACE_TINT_DESC',
  },
];

export interface ThemeCustomizerProps {
  /** Whether the customizer is open */
  isOpen?: boolean;
  /** Callback when closed */
  onClose?: () => void;
  /** Additional CSS classes */
  className?: string;
}

/**
 * ThemeCustomizer - UI component for customizing theme colors
 *
 * @example
 * <ThemeCustomizer isOpen={true} onClose={() => setOpen(false)} />
 */
export function ThemeCustomizer({ isOpen = true, onClose, className }: ThemeCustomizerProps) {
  // onClose available for external close handling
  void onClose;
  const { t } = useI18n(['settings', 'common']);
  const activeThemeId = useActiveThemeId();
  const mode = useColorMode();

  const themeName = (
    Object.keys(themes).includes(activeThemeId) ? activeThemeId : 'aurora'
  ) as ThemeName;
  const currentTheme = themes[themeName];

  // Legacy customization — no-ops in new Zustand-based system
  const userOverrides = {} as Record<string, string | undefined>;
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const setUserOverride = (_key: CustomizableColorKey, _value: string | null) => {};
  const resetOverrides = () => {};
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const applyPreset = (_presetKey: string) => {};
  const getEffectiveColor = (key: CustomizableColorKey): string => {
    const baseColors = currentTheme.colors[mode];
    switch (key) {
      case 'primary':
        return baseColors.primary;
      case 'secondary':
        return baseColors.secondary;
      case 'accent':
        return baseColors.accent;
      case 'cardFill':
        return baseColors.surface;
      case 'cardBorder':
        return baseColors.border;
      case 'surfaceTint':
        return baseColors.surface;
      default:
        return baseColors.primary;
    }
  };

  if (!isOpen) return null;

  return (
    <motion.div
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 10 }}
      className={clsx(
        'p-4 rounded-xl',
        'bg-surface border border-[var(--surface-border)] surface-backdrop surface-noise',
        className
      )}
      data-testid="theme-customizer"
    >
      {/* Header */}
      <div className="flex items-center justify-between mb-4">
        <h3 className="text-lg font-semibold text-text flex items-center gap-2">
          <SwatchIcon className="w-5 h-5" />
          {t('THEME.CUSTOMIZE')}
        </h3>
        <button
          onClick={resetOverrides}
          className={clsx(
            'flex items-center gap-1 px-2 py-1 rounded-md text-sm',
            'text-text-secondary hover:text-text hover:bg-primary/10',
            'transition-colors duration-200'
          )}
          aria-label={t('THEME.RESET_ALL')}
        >
          <ArrowPathIcon className="w-4 h-4" />
          {t('THEME.RESET_ALL')}
        </button>
      </div>

      {/* Current Theme Info */}
      <div className="mb-4 p-2 rounded-lg bg-primary/10 text-sm">
        <span className="text-text-secondary">{t('THEME.BASE_THEME')} </span>
        <span className="text-text font-medium capitalize">{themeName}</span>
        <span className="text-text-secondary"> ({mode})</span>
      </div>

      {/* Color Presets */}
      <div className="mb-6">
        <h4 className="text-sm font-medium text-text mb-2">{t('THEME.QUICK_PRESETS')}</h4>
        <div className="flex flex-wrap gap-2">
          {Object.entries(colorPresets).map(([name, preset]) => (
            <button
              key={name}
              onClick={() => applyPreset(name)}
              className={clsx(
                'px-3 py-1.5 rounded-lg text-sm font-medium',
                'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
                'hover:bg-primary/10 hover:border-primary/30',
                'transition-colors duration-200',
                'capitalize'
              )}
              data-testid={`preset-${name}`}
            >
              <span
                className="inline-block w-3 h-3 rounded-full mr-2"
                style={{ backgroundColor: preset.colors.primary }}
              />
              {name}
            </button>
          ))}
        </div>
      </div>

      {/* Color Options */}
      <div className="space-y-4">
        <h4 className="text-sm font-medium text-text">{t('THEME.CUSTOM_COLORS')}</h4>
        {colorOptions.map(({ key, labelKey, descriptionKey }) => {
          const effectiveColor = getEffectiveColor(key);
          const hasOverride = userOverrides[key] !== undefined;
          const label = t(labelKey);

          return (
            <div key={key} className="flex items-center gap-4" data-testid={`color-option-${key}`}>
              <div className="flex-1">
                <label className="text-sm font-medium text-text">{label}</label>
                <p className="text-xs text-text-secondary">{t(descriptionKey)}</p>
              </div>

              <div className="flex items-center gap-2">
                {/* Color Preview */}
                <div
                  className="w-8 h-8 rounded-lg border border-[var(--surface-border)]"
                  style={{ backgroundColor: effectiveColor }}
                />

                {/* Color Input */}
                <input
                  type="color"
                  value={effectiveColor}
                  onChange={(e) => setUserOverride(key, e.target.value)}
                  className={clsx(
                    'w-10 h-10 rounded-lg cursor-pointer',
                    'border-2 border-[var(--surface-border)]',
                    'hover:border-primary/50 transition-colors'
                  )}
                  aria-label={`Select ${label}`}
                />

                {/* Reset Button */}
                {hasOverride && (
                  <button
                    onClick={() => setUserOverride(key, null)}
                    className={clsx(
                      'px-2 py-1 rounded text-xs',
                      'text-text-secondary hover:text-text',
                      'hover:bg-primary/10 transition-colors'
                    )}
                    aria-label={`${t('ACTIONS.RESET')} ${label}`}
                  >
                    {t('ACTIONS.RESET')}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {/* Active Overrides Summary */}
      {Object.keys(userOverrides).length > 0 && (
        <div className="mt-4 pt-4 border-t border-[var(--surface-border)]">
          <p className="text-xs text-text-secondary">
            {t('THEME.CUSTOM_APPLIED', {
              count: Object.keys(userOverrides).length,
            })}
          </p>
        </div>
      )}
    </motion.div>
  );
}

export default ThemeCustomizer;
