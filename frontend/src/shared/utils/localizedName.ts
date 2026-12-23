/**
 * Pick a translated name: the text in the user's language, else the English text, else the
 * fallback. One helper for every catalog name that carries a locale map: a field's
 * `displayNames` (fallback: its default display name) and an enum value's `valueNames`
 * (fallback: the stored value).
 *
 * A regional language (`fr-CA`) tries its own text first, then the base language (`fr`).
 */
export function pickLocalized(
  names: Readonly<Record<string, string>> | null | undefined,
  language: string | undefined,
  fallback: string
): string {
  const text = (code: string | undefined): string | undefined => {
    const value = code ? names?.[code] : undefined;
    return typeof value === 'string' && value.trim() ? value.trim() : undefined;
  };
  const base = language?.split('-')[0];
  return text(language) ?? text(base) ?? text('en') ?? fallback;
}

/**
 * An enum field's `valueNames` narrowed from the wire: stored value to locale to text. Entries
 * that are not text maps are dropped; a field with none reads as `{}`.
 */
export function readValueNames(raw: unknown): Record<string, Record<string, string>> {
  const names: Record<string, Record<string, string>> = {};
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return names;
  for (const [value, byLocale] of Object.entries(raw)) {
    if (!byLocale || typeof byLocale !== 'object' || Array.isArray(byLocale)) continue;
    const texts = Object.fromEntries(
      Object.entries(byLocale).filter(
        (entry): entry is [string, string] => typeof entry[1] === 'string' && entry[1].trim() !== ''
      )
    );
    if (Object.keys(texts).length > 0) names[value] = texts;
  }
  return names;
}
