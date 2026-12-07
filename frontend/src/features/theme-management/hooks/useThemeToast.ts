/**
 * Theme change undo toast hook.
 *
 * Shows a 10-second toast with undo action when a theme is applied.
 */

import { useCallback } from 'react';
import { toast } from '@/config/design-system';
import { useI18n } from '@/i18n';
import { useThemeActions } from '@/stores/themeStore';

export function useThemeToast() {
  const { t } = useI18n('common');
  const { revertToPreviousTheme } = useThemeActions();

  const showThemeChangedToast = useCallback(
    (themeName: string) => {
      toast(t('THEME_TOAST.CHANGED_TO', { name: themeName }), {
        duration: 10000,
        action: {
          label: t('THEME_TOAST.UNDO'),
          onClick: () => revertToPreviousTheme(),
        },
      });
    },
    [t, revertToPreviousTheme]
  );

  return { showThemeChangedToast };
}
