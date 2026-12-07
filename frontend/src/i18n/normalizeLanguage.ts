/**
 * Normalise a detected language into a BCP-47 tag `Intl` accepts.
 *
 * The browser (or a value cached from an earlier session) can hand the detector
 * a POSIX-style locale — `en-US@posix`, `en_US.UTF-8`, `C` — and i18next stores
 * it verbatim as `i18n.language`. Every `Intl.*` constructor then throws
 * `RangeError: Invalid language tag`, and because many surfaces pass
 * `i18n.language` straight to `Intl`, a whole page (the asset detail) fails to
 * render rather than one date.
 *
 * Doing it once, at detection, fixes every consumer: the codeset (`.UTF-8`) and
 * modifier (`@posix`) are dropped, `_` becomes `-`, and the result is
 * canonicalised. Anything still unusable (`C`, `POSIX`, garbage) becomes the
 * app's fallback language.
 */
export const FALLBACK_LANGUAGE = 'en';

export function normalizeLanguage(raw: string | null | undefined): string {
  if (!raw) return FALLBACK_LANGUAGE;
  const cleaned = raw.split('@')[0].split('.')[0].replace(/_/g, '-').trim();
  if (!cleaned || /^(c|posix)$/i.test(cleaned)) return FALLBACK_LANGUAGE;
  try {
    const [canonical] = Intl.getCanonicalLocales(cleaned);
    return canonical || FALLBACK_LANGUAGE;
  } catch {
    return FALLBACK_LANGUAGE;
  }
}
