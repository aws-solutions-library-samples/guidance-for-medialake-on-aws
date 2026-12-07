/**
 * Safe translation of node-manifest-sourced text (labels, descriptions,
 * placeholders, option labels).
 *
 * Node manifests are DATA, not translation catalogues. Every shipped node
 * declares its field text as literal English (`"Expires In (seconds)"`,
 * `"s3://bucket/path"`), while the design docs reserve the option of declaring
 * an i18n key instead (`"NODES.IMAGE_GENERATION.FIELDS.PROMPT"`). Both forms
 * reach the form renderers, which passed them straight to `t()`.
 *
 * That silently corrupted the literal form. i18next's `nsSeparator` defaults to
 * `':'` and the app never overrides it (see `src/i18n/i18n.ts`, which sets
 * `keySeparator` only), so `t()` treats everything before the first colon as a
 * namespace and returns only the remainder on a miss:
 *
 * ```
 * t('s3://bucket/key')                       -> '//bucket/key'
 * t('Explicit s3:// URI to sign, …')          -> '// URI to sign, …'
 * t('… Selection order does not matter: the node tries …') -> ' the node tries …'
 * ```
 *
 * Turning `nsSeparator` off globally is not an option: ~20 call sites legitimately
 * use the `namespace:KEY` form (e.g. `t('common:ACTIONS.EDIT')`). So the fix
 * belongs here, at the manifest boundary: translate only when the string is
 * shaped like a key, otherwise pass it through untouched.
 */

/**
 * A string is treated as an i18n key only when it looks like one: dotted
 * SCREAMING_SNAKE segments, no whitespace and no punctuation that would trip
 * the namespace/key separators.
 *
 * Matches:    `FORM.SELECT_PARENT_FIRST`, `NODES.PRESIGN_URL.FIELDS.PURPOSE`
 * Rejects:    `Expires In (seconds)`, `s3://bucket/key`, `Audio or video`
 */
const I18N_KEY_PATTERN = /^[A-Z][A-Z0-9_]*(\.[A-Z0-9_]+)*$/;

/** True when `value` is shaped like an i18n key rather than display copy. */
export function looksLikeI18nKey(value: string): boolean {
  return I18N_KEY_PATTERN.test(value);
}

/** The subset of an i18n `t` function this helper needs. */
export type TranslateFn = (key: string, options?: Record<string, unknown>) => string;

/**
 * Wrap a `t` function so manifest-sourced text survives untranslated.
 *
 * Real keys still resolve through `t` (so `FORM.*` copy and any future
 * `NODES.*` manifest keys are translated); literal display copy is returned
 * verbatim instead of being truncated at its first colon.
 *
 * @param t - The namespace-bound translate function from `useI18n`.
 * @returns A translate function safe to apply to manifest text.
 */
export function manifestAwareT(t: TranslateFn): TranslateFn {
  return (key: string, options?: Record<string, unknown>) => {
    if (typeof key !== 'string' || key === '') return key;
    return looksLikeI18nKey(key) ? t(key, options) : key;
  };
}
