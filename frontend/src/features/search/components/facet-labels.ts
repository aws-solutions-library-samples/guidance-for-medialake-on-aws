/**
 * Facet label resolution, shared by the facet panel and the active-filter chips.
 *
 * Its own module (like `sort-options.ts`) so both components import ONE definition: a
 * chip labelled differently from the facet group it came from is a chip the user cannot
 * trace back to a control.
 */

/** Minimal shape of i18next's `t`, so this module needs no i18n import. */
export type FacetTranslate = (key: string, options: { defaultValue: string }) => string;

/** Humanize a facet field id into a fallback label (e.g. asset_type → Asset type). */
export function fieldLabel(field: string): string {
  const spaced = field.replace(/[_-]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * The i18n key for a facet field id: `documentKind` and `document_kind` both become
 * `DOCUMENT_KIND`, so the same logical facet resolves to one translation regardless of
 * which casing the backend sends.
 *
 * `.` is flattened to `_` along with `-` and whitespace, and that is not cosmetic:
 * i18next is configured with `keySeparator: '.'`, so a dotted field id like
 * `content.documentKind` would be read as the NESTED path
 * `FACETS → CONTENT → DOCUMENT_KIND`. No locale file has that shape, so every dotted
 * facet — result type, asset type, status, format, lane — missed its translation and
 * silently fell through to the backend's English label.
 *
 * The whole field id is the key, never just its last segment: `…-video-codec` and
 * `…-audio-codec` are two different facets that must read "Video codec" and
 * "Audio codec", and a last-segment key would collapse them into one string.
 */
export function facetLabelKey(field: string): string {
  return `search:FACETS.${field
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[-\s.]+/g, '_')
    .toUpperCase()}`;
}

/**
 * The label to show for a facet.
 *
 * Resolution order: a translation for the field id, then the backend's friendly name,
 * then the humanized id.
 *
 * The backend label is NOT translatable — it is the binding's logical name, stored once
 * per tenant in whatever language the author typed. Rendering it directly is why the
 * French UI showed English facet headings. Translating by FIELD ID instead is what makes
 * a facet localizable at all; the backend label stays as the fallback so a facet the UI
 * has never heard of still gets the most specific name available rather than a raw key.
 *
 * `t` is optional so non-rendering callers (and tests asserting the raw fallback order)
 * can resolve a label without an i18n context.
 *
 * `||`, not `??`: a binding whose logical name is blank arrives as `""`, which `??`
 * would keep — rendering an empty heading above a working facet.
 */
export function facetLabel(field: string, label?: string | null, t?: FacetTranslate): string {
  const fallback = label?.trim() || fieldLabel(field);
  return t ? t(facetLabelKey(field), { defaultValue: fallback }) : fallback;
}

/**
 * Value labels for facets whose values are a closed platform vocabulary.
 *
 * Every other facet value is data (a tag, a codec, a speaker name) and renders as written,
 * which is why these are named maps and not a rule.
 *
 * `FACET_VALUE_LABEL_KEYS` spells out each value's key so the i18n sync check sees each one:
 * `entity.analysisStatus` reuses the entity
 * badge's words, so the filter, its chip and the badge on each result read the same.
 */
const FACET_VALUE_LABEL_KEYS: Readonly<Record<string, Readonly<Record<string, string>>>> = {
  'entity.analysisStatus': {
    live: 'entities:ANALYSIS_STATUS.LIVE',
    final: 'entities:ANALYSIS_STATUS.FINAL',
  },
};

/**
 * Facets whose VALUES are a closed vocabulary the UI already translates, keyed by field
 * id, to the i18n prefix holding those words. Without this the storage-tier facet reads
 * `offline` / `nearline` in every language, beside a translated heading.
 */
const TRANSLATED_FACET_VALUES: Readonly<Record<string, string>> = {
  'asset.storageTier': 'assets:STORAGE_TIER',
};

/**
 * The label to show for one facet value: its translation when the facet's values are a
 * known vocabulary, else the value itself (an unknown value is still shown, never hidden).
 */
export function facetValueLabel(field: string, value: string, t?: FacetTranslate): string {
  const key = FACET_VALUE_LABEL_KEYS[field]?.[value];
  if (key) return t ? t(key, { defaultValue: value }) : value;
  const prefix = TRANSLATED_FACET_VALUES[field];
  if (!prefix || !t) return value;
  return t(`${prefix}.${value.toUpperCase()}`, { defaultValue: value });
}
