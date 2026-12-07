import React, { useState } from 'react';
import { Button, Card } from '@/config/design-system';
import { Dialog } from '@/shared/components/ui/primitives';
import { useActiveThemeId, useColorMode, useThemeActions } from '@/stores/themeStore';
import { themes, ThemeName } from '@/config/themes';
import { ThemeCustomizer } from '@/shared/components/ui/ThemeCustomizer';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  Sun as SunIcon,
  Moon as MoonIcon,
  Sparkles as SparklesIcon,
  Zap as BoltIcon,
  LayoutGrid as RectangleGroupIcon,
  MousePointerClick as CursorArrowRippleIcon,
  Paintbrush as PaintBrushIcon,
  Palette as SwatchIcon,
  Square as SquareIcon,
  Cat as CatIcon,
  Building2 as CityIcon,
  Ghost as GhostIcon,
  Snowflake as SnowflakeIcon,
  Gem as GemIcon,
  Mountain as MountainIcon,
  Layers as LayersIcon,
  Haze as HazeIcon,
} from 'lucide-react';

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
}

const themeIcons: Record<ThemeName, React.ComponentType<{ className?: string }>> = {
  aurora: SparklesIcon,
  neon: BoltIcon,
  waves: CursorArrowRippleIcon,
  silk: PaintBrushIcon,
  brutalist: RectangleGroupIcon,
  classic: SquareIcon,
  slate: LayersIcon,
  mist: HazeIcon,
  catppuccin: CatIcon,
  'tokyo-night': CityIcon,
  dracula: GhostIcon,
  nord: SnowflakeIcon,
  frost: GemIcon,
  obsidian: MountainIcon,
};

export function SettingsModal({ isOpen, onClose }: SettingsModalProps) {
  const activeThemeId = useActiveThemeId();
  const mode = useColorMode();
  const actions = useThemeActions();
  const themeName = (
    Object.keys(themes).includes(activeThemeId) ? activeThemeId : 'aurora'
  ) as ThemeName;
  const setThemeName = (name: ThemeName) => actions.selectBuiltInTheme(name);
  const toggleMode = () => actions.toggleColorMode();
  const [showCustomizer, setShowCustomizer] = useState(false);
  const { t } = useI18n(['settings', 'common']);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg">
      {/* Header */}
      <div className="flex flex-col gap-1 text-center mb-6">
        <h2 className="text-2xl font-bold text-text">{t('THEME.TITLE')}</h2>
        <p className="text-sm font-normal text-text-secondary">{t('THEME.SUBTITLE')}</p>
      </div>

      {/* Body */}
      <div>
        {/* Light/Dark Mode Toggle */}
        <div className="mb-8">
          <h3 className="text-lg font-semibold mb-4 text-text">{t('APPEARANCE.MODE')}</h3>
          <div className="flex gap-3">
            <Button
              variant={mode === 'light' ? 'primary' : 'default'}
              className={clsx('flex-1 h-12', mode === 'light' && 'scale-105')}
              onPress={() => mode === 'dark' && toggleMode()}
            >
              <SunIcon className="w-5 h-5" />
              <span
                className={clsx(
                  'font-medium',
                  mode === 'light' ? 'text-text' : 'text-text-secondary'
                )}
              >
                {t('APPEARANCE.LIGHT_MODE')}
              </span>
            </Button>

            <Button
              variant={mode === 'dark' ? 'primary' : 'default'}
              className={clsx('flex-1 h-12', mode === 'dark' && 'scale-105')}
              onPress={() => mode === 'light' && toggleMode()}
            >
              <MoonIcon className="w-5 h-5" />
              <span
                className={clsx(
                  'font-medium',
                  mode === 'dark' ? 'text-text' : 'text-text-secondary'
                )}
              >
                {t('APPEARANCE.DARK_MODE')}
              </span>
            </Button>
          </div>
        </div>

        {/* Theme Selection */}
        <div>
          <h3 className="text-lg font-semibold mb-4 text-text">{t('THEME.STYLE')}</h3>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            {Object.entries(themes).map(([key, theme]) => {
              const IconComponent = themeIcons[key as ThemeName];
              const isSelected = themeName === key;

              return (
                <Card
                  key={key}
                  role="button"
                  tabIndex={0}
                  onClick={() => setThemeName(key as ThemeName)}
                  onKeyDown={(e) => e.key === 'Enter' && setThemeName(key as ThemeName)}
                  className={clsx('cursor-pointer', isSelected && 'transform scale-105')}
                >
                  <Card.Body className="p-4">
                    <div className="flex items-center gap-3">
                      <div
                        className={clsx(
                          'p-2 rounded-lg',
                          // Tonal tints instead of a second translucent
                          // surface layer inside the glass modal.
                          isSelected ? 'bg-[var(--color-primary-subtle)]' : 'bg-surface-variant'
                        )}
                      >
                        <IconComponent
                          className={clsx(
                            'w-6 h-6',
                            isSelected ? 'text-text' : 'text-text-secondary'
                          )}
                        />
                      </div>
                      <div className="flex-1">
                        <h4
                          className={clsx(
                            'font-semibold text-base',
                            isSelected ? 'text-text' : 'text-text-secondary'
                          )}
                        >
                          {theme.displayName}
                        </h4>
                        <p
                          className={clsx(
                            'text-sm',
                            isSelected ? 'text-text-secondary' : 'text-text-secondary/70'
                          )}
                        >
                          {theme.description}
                        </p>
                      </div>
                      {isSelected && <div className="w-3 h-3 rounded-full bg-primary" />}
                    </div>
                  </Card.Body>
                </Card>
              );
            })}
          </div>
        </div>

        {/* Custom Colors Section */}
        <div className="mt-8">
          <div className="flex items-center justify-between mb-4">
            <h3 className="text-lg font-semibold text-text">{t('THEME.CUSTOM_COLORS')}</h3>
            <Button variant="default" size="sm" onPress={() => setShowCustomizer(!showCustomizer)}>
              <SwatchIcon className="w-4 h-4" />
              {showCustomizer ? t('THEME.HIDE_CUSTOMIZER') : t('THEME.CUSTOMIZE')}
            </Button>
          </div>

          {showCustomizer && (
            <ThemeCustomizer
              isOpen={showCustomizer}
              onClose={() => setShowCustomizer(false)}
              className="mt-4"
            />
          )}
        </div>

        {/* Close Button */}
        <div className="flex justify-end mt-8">
          <Button className={clsx('px-6')} onPress={onClose}>
            {t('ACTIONS.CLOSE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
