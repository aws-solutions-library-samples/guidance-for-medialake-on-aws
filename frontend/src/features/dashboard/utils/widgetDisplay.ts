/**
 * widgetDisplay — localized widget title/description resolution.
 *
 * The server widget catalog carries a single (English) title/description
 * string per definition, but the locale files ship translations under
 * `WIDGETS.{CONSTANT_CASE_TYPE}.TITLE/DESC`. These helpers prefer the local
 * translation for the active language and fall back to the server string, so
 * new server-side widget types still render (untranslated) before locale
 * files catch up.
 */

/** Shape of the app's `useI18n` translate function (see hooks/useI18n.ts). */
type TranslateFn = (key: string, options?: Record<string, unknown>) => string;

/** "my-recent-assets" -> "MY_RECENT_ASSETS" (locale key segment). */
export function widgetTypeKey(type: string): string {
  return type.replace(/[-\s]+/g, '_').toUpperCase();
}

/** Localized widget title, falling back to the (server) fallback string. */
export function widgetTitle(t: TranslateFn, type: string, fallback?: string): string {
  return t(`WIDGETS.${widgetTypeKey(type)}.TITLE`, { defaultValue: fallback ?? type });
}

/** Localized widget description, falling back to the (server) fallback string. */
export function widgetDescription(t: TranslateFn, type: string, fallback?: string): string {
  return t(`WIDGETS.${widgetTypeKey(type)}.DESC`, { defaultValue: fallback ?? '' });
}
