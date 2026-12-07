/**
 * i18n Module Exports
 *
 * This module provides all internationalization utilities for the application.
 * Use these exports for consistent i18n implementation across components.
 */

// Core i18n instance
export { default as i18n } from './i18n';

// Types
export type { I18nNamespace, SupportedLanguageCode } from './i18n';
export type { TFunction } from 'i18next';

/** Narrowed translation function type for use outside React components */
export type TranslateFn = (key: string, options?: Record<string, unknown>) => string;

// React integration - prefer useI18n hook over direct useTranslation
export { Trans, Translation } from 'react-i18next';

// Re-export the custom hook as the primary way to use translations
export { useI18n, type I18nNamespace as Namespace } from '@/hooks/useI18n';
export { toSupportedLanguage } from './supportedLanguage';

/**
 * Supported languages configuration
 * Add new languages here when expanding i18n support
 */
export const supportedLanguages = [
  { code: 'en', name: 'English', nativeName: 'English', dir: 'ltr' },
  { code: 'fr', name: 'French', nativeName: 'Français', dir: 'ltr' },
] as const;

/**
 * Type for supported language codes
 */
export type SupportedLanguage = (typeof supportedLanguages)[number]['code'];

/**
 * Get language configuration by code
 */
export function getLanguageConfig(code: SupportedLanguage) {
  return supportedLanguages.find((lang) => lang.code === code);
}

/**
 * Check if a language code is supported
 */
export function isLanguageSupported(code: string): code is SupportedLanguage {
  return supportedLanguages.some((lang) => lang.code === code);
}
