import { Sun as SunIcon, Moon as MoonIcon } from 'lucide-react';
import { useColorMode, useThemeActions } from '@/stores/themeStore';
import { useI18n } from '@/i18n';

interface ThemeToggleProps {
  showTooltip?: boolean;
}

export function ThemeToggle({ showTooltip = false }: ThemeToggleProps) {
  const mode = useColorMode();
  const { toggleColorMode } = useThemeActions();
  const { t } = useI18n('common');
  const label =
    mode === 'dark' ? t('NAVIGATION.SWITCH_TO_LIGHT_MODE') : t('NAVIGATION.SWITCH_TO_DARK_MODE');

  return (
    <button
      onClick={toggleColorMode}
      className={`flex items-center justify-center w-6 h-6 bg-transparent border-none cursor-pointer transition-all duration-300 opacity-70 hover:opacity-100 hover:scale-110 hover:rotate-[20deg] ${showTooltip ? 'tooltip-trigger relative' : ''}`}
      aria-label={label}
    >
      {mode === 'dark' ? (
        <MoonIcon className="w-5 h-5 text-text transition-all duration-300 hover:text-primary hover:drop-shadow-[0_0_8px_var(--color-primary-glow)]" />
      ) : (
        <SunIcon className="w-5 h-5 text-text fill-text transition-all duration-300 hover:text-status-warning-text hover:fill-status-warning-text hover:drop-shadow-[0_0_8px_rgba(251,191,36,0.5)]" />
      )}
      {showTooltip && <span className="tooltip">{label}</span>}
    </button>
  );
}
