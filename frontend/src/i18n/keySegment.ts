/**
 * Translation keys are SCREAMING_SNAKE_CASE (enforced by
 * `src/i18n/__tests__/i18n.test.ts`). Some keys are addressed with a trailing
 * segment taken from runtime data — a document type, a facet axis, a job state,
 * an error code — and that value arrives in whatever shape the API uses.
 *
 * `toKeySegment` maps such a value onto the key convention, so
 * `t(`templates:CATALOG.DOC_TYPE.${toKeySegment(docType)}`)` resolves whether the
 * API said `docType`, `doc-type`, or `DOC_TYPE`.
 *
 * Without it a renamed key fails silently: i18next falls back to rendering the
 * key itself, so the UI shows `CATALOG.DOC_TYPE.pipeline` instead of throwing.
 *
 * Import this module directly rather than through the `@/i18n` barrel. Tests
 * commonly `vi.mock('@/i18n')` to stub `useI18n`, and a barrel re-export would
 * make this function undefined in every one of them.
 */
export const toKeySegment = (value: string): string =>
  value
    // camelCase / PascalCase boundaries become underscores.
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    // Hyphenated values (error codes such as TEMPLATE-001) use underscores.
    .replace(/-/g, '_')
    .toUpperCase();
