import { useTranslation } from 'react-i18next';
import { useCallback } from 'react';
import type { SupportedLanguage } from '@/i18n';
import { toSupportedLanguage } from '@/i18n/supportedLanguage';
import type { resources } from '@/i18n/i18n';

/**
 * Available i18n namespaces
 */
export type I18nNamespace = keyof (typeof resources)['en'];

/**
 * Simplified translation function type to avoid deep type instantiation
 */
type TranslationFunction = (key: string, options?: Record<string, unknown>) => string;

/**
 * Return type for useI18n hook
 */
interface UseI18nReturn {
  /** Translation function - accepts any translation key */
  t: TranslationFunction;
  /** i18next instance */
  i18n: ReturnType<typeof useTranslation>['i18n'];
  /** Current language code */
  currentLanguage: SupportedLanguage;
  /** Change the current language */
  changeLanguage: (lng: SupportedLanguage) => Promise<void>;
  /** Whether the current language is RTL */
  isRTL: boolean;
  /** Whether i18n is ready */
  ready: boolean;
}

/**
 * Enhanced i18n hook with language switching and RTL support.
 *
 * Provides:
 * - Translation function with access to all namespaces
 * - Language switching with DOM updates (lang, dir attributes)
 * - RTL detection
 * - Ready state for async scenarios
 *
 * @param namespace - The namespace(s) to use for translations
 * @returns Object with translation function and utilities
 *
 * @example
 * ```tsx
 * // Single namespace
 * const { t } = useI18n('common');
 * t('ACTIONS.SAVE');
 *
 * // Multiple namespaces
 * const { t } = useI18n(['common', 'settings']);
 * t('TITLE');
 *
 * // Language switching
 * const { changeLanguage, currentLanguage } = useI18n();
 * changeLanguage('fr');
 * ```
 */
export function useI18n(namespace?: I18nNamespace | I18nNamespace[]): UseI18nReturn {
  const { t, i18n, ready } = useTranslation(namespace);

  const changeLanguage = useCallback(
    async (lng: SupportedLanguage) => {
      // i18n.ts keeps <html lang dir> in step on every languageChanged.
      await i18n.changeLanguage(lng);

      // Persist language preference
      localStorage.setItem('i18nextLng', lng);
    },
    [i18n]
  );

  return {
    // Cast to simplified type to avoid TS2589 deep instantiation errors
    t: t as unknown as TranslationFunction,
    i18n,
    currentLanguage: toSupportedLanguage(i18n.language),
    changeLanguage,
    isRTL: i18n.dir() === 'rtl',
    ready,
  };
}
