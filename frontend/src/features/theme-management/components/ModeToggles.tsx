/**
 * ModeToggles — Light/Dark toggle + "Reduce effects" switch.
 *
 * Used in the Appearance tab and ThemeProfileEditor. Glass/solid is no
 * longer a user-facing mode: each theme owns its surface style, and the
 * only effect-related user control is the Reduce-effects
 * accessibility/performance setting.
 */

import { Sun, Moon, Sparkles } from 'lucide-react';
import { Switch } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useColorMode, useReduceEffects, useThemeActions } from '@/stores/themeStore';

interface ModeTogglesProps {
  /** Override color mode (for editor state) */
  colorMode?: 'light' | 'dark';
  /** Override handlers (for editor state) */
  onColorModeChange?: (mode: 'light' | 'dark') => void;
}

export function ModeToggles({ colorMode: colorModeProp, onColorModeChange }: ModeTogglesProps) {
  const { t } = useI18n(['settings', 'common']);
  const storeColorMode = useColorMode();
  const reduceEffects = useReduceEffects();
  const { setColorMode, setReduceEffects } = useThemeActions();

  const colorMode = colorModeProp ?? storeColorMode;
  const isDark = colorMode === 'dark';

  const handleColorModeToggle = (checked: boolean) => {
    const newMode = checked ? 'dark' : 'light';
    if (onColorModeChange) {
      onColorModeChange(newMode);
    } else {
      setColorMode(newMode);
    }
  };

  return (
    <div className="flex items-center justify-between gap-6">
      {/* Light/Dark toggle */}
      <div className="flex items-center gap-2">
        <Sun className="w-4 h-4 text-text-secondary" />
        <Switch
          isSelected={isDark}
          onChange={handleColorModeToggle}
          aria-label={t('APPEARANCE.THEME_MODE')}
        >
          <span className="text-sm text-text">
            {isDark ? t('APPEARANCE.DARK_MODE') : t('APPEARANCE.LIGHT_MODE')}
          </span>
        </Switch>
        <Moon className="w-4 h-4 text-text-secondary" />
      </div>

      {/* Reduce effects — accessibility/performance */}
      <div className="flex items-start gap-2">
        <Sparkles className="w-4 h-4 mt-0.5 text-text-secondary" />
        <Switch
          isSelected={reduceEffects}
          onChange={setReduceEffects}
          aria-label={t('APPEARANCE.REDUCE_EFFECTS')}
        >
          <span className="flex flex-col">
            <span className="text-sm text-text">{t('APPEARANCE.REDUCE_EFFECTS')}</span>
            <span className="text-xs text-text-secondary">
              {t('APPEARANCE.REDUCE_EFFECTS_DESC')}
            </span>
          </span>
        </Switch>
      </div>
    </div>
  );
}
