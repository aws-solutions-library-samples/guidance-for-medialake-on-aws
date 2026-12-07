import type { SupportedLanguage } from './index';

/** Codes with translations. Kept in step with `supportedLanguages` in `./index`. */
export const SUPPORTED_LANGUAGE_CODES: readonly SupportedLanguage[] = ['en', 'fr'];

/**
 * The supported language a detected tag stands for.
 *
 * Detection keeps the browser's region (`en-US`, `fr-CA`), which matches no
 * supported code, so anything comparing against `supportedLanguages` (the
 * language pickers) would select nothing. Unsupported languages map to English,
 * the fallback the translations already use.
 *
 * Lives outside `./index` because that barrel re-exports `useI18n`, which needs
 * this at runtime.
 */
export function toSupportedLanguage(language: string | null | undefined): SupportedLanguage {
  const base = (language ?? '').split('-')[0].toLowerCase();
  return (SUPPORTED_LANGUAGE_CODES as readonly string[]).includes(base)
    ? (base as SupportedLanguage)
    : 'en';
}
