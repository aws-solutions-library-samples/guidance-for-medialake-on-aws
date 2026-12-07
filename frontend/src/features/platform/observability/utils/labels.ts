/**
 * Operator-facing labels for the machine identifiers this surface carries.
 *
 * Everything on the observability API is an identifier: `platform_ops`,
 * `ASSET_NOT_FOUND`, `CRITICAL`, `pending`, `error_rate`. Rendering those verbatim was
 * the single largest legibility problem on the page — the timeline's row labels and
 * the domain page's heading were raw slugs, and the inbox led with an error code and
 * an uppercase enum.
 *
 * **Translate-with-fallback, not a hardcoded map.** Each lookup asks i18n for a key
 * and falls back to a humanised form of the identifier when there is no translation.
 * That matters because the identifier space is open: domains come from
 * `LambdaLayers.DOMAIN_LAYER_NAMES` and error codes from the taxonomy, both of which
 * grow without this file changing. A closed map would render a new domain as blank or
 * throw; this renders it as `Brand New` until somebody adds the key. The alternative —
 * shipping a copy of the domain list here — is a second source of truth that goes
 * stale silently, which is the failure this whole feature exists to stop.
 *
 * The raw identifier is never hidden. Every caller keeps it available as secondary
 * detail or a `title`, because an operator pasting an error code into a search needs
 * the exact string, and the friendly name is for scanning rather than for citing.
 */

/** i18n `t` narrowed to what these helpers need, so they take no React dependency. */
type Translate = (key: string, options?: Record<string, unknown>) => string;

const I18N_ROOT = 'PLATFORM_OBSERVABILITY.LABELS';

/**
 * Identifier → i18n key segment, per the repo's SCREAMING_SNAKE_CASE convention.
 *
 * The identifiers themselves are whatever the backend uses (`platform_ops`,
 * `pending`, `assets-table`), and the locale files may not carry lowercase or
 * hyphenated key segments — the i18n gate enforces `[A-Z0-9][A-Z0-9_]*` per
 * segment. Normalising here keeps the caller passing the raw identifier.
 */
function keySegment(value: string): string {
  const cleaned = value
    .replace(/[^a-zA-Z0-9]+/g, '_')
    .toUpperCase()
    .replace(/^_+|_+$/g, '');
  return cleaned || 'UNKNOWN';
}

/**
 * `platform_ops` → `Platform ops`; `ASSET_NOT_FOUND` → `Asset not found`.
 *
 * Sentence case rather than title case: these appear in running prose and table
 * cells, and title-casing every word reads as a proper noun where most of these are
 * descriptions.
 */
export function humanizeIdentifier(value: string): string {
  const words = value
    .replace(/[_-]+/g, ' ')
    .replace(/([a-z\d])([A-Z])/g, '$1 $2')
    .trim()
    .toLowerCase();
  if (!words) return value;
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/**
 * Ask i18n for `key`, falling back to `fallback` when the key is absent.
 *
 * i18next returns the key itself for a miss, which would put
 * `PLATFORM_OBSERVABILITY.LABELS.DOMAIN.brand_new` on screen. Comparing against the
 * key is how we detect that without configuring a global missing-key handler that
 * would change behaviour for every other feature.
 */
function translateOr(t: Translate, key: string, fallback: string): string {
  const translated = t(key, { defaultValue: '' });
  return translated && translated !== key ? translated : fallback;
}

/** Display name for a domain, e.g. `platform_ops` → "Platform operations". */
export function domainLabel(t: Translate, domain: string): string {
  return translateOr(t, `${I18N_ROOT}.DOMAIN.${keySegment(domain)}`, humanizeIdentifier(domain));
}

/** Display name for a taxonomy severity, e.g. `CRITICAL` → "Critical". */
export function severityLabel(t: Translate, severity: string): string {
  return translateOr(
    t,
    `${I18N_ROOT}.SEVERITY.${keySegment(severity)}`,
    humanizeIdentifier(severity)
  );
}

/**
 * Display name for an inbox state.
 *
 * These labels already existed — the status filter dropdown has had translated
 * options all along — while the rows two components away rendered the raw enum. Same
 * words, one lookup now.
 */
export function statusLabel(t: Translate, status: string): string {
  return translateOr(t, `${I18N_ROOT}.STATUS.${keySegment(status)}`, humanizeIdentifier(status));
}

/** Display name for a health-issue kind, e.g. `dlq_backlog` → "Failed-message backlog". */
export function issueTypeLabel(t: Translate, type: string): string {
  return translateOr(t, `${I18N_ROOT}.ISSUE.${keySegment(type)}`, humanizeIdentifier(type));
}

/** Display name for an error code, e.g. `ASSET_NOT_FOUND` → "Asset not found". */
export function errorCodeLabel(t: Translate, code: string): string {
  return translateOr(t, `${I18N_ROOT}.ERROR_CODE.${keySegment(code)}`, humanizeIdentifier(code));
}

/** Display name for a self-test dependency check, e.g. `assets-table` → "Assets table". */
export function checkLabel(t: Translate, id: string): string {
  return translateOr(t, `${I18N_ROOT}.CHECK.${keySegment(id)}`, humanizeIdentifier(id));
}

/**
 * Display name for a tenant scope.
 *
 * `PLATFORM` is a sentinel, not a tenant id — it is where a message lands when the
 * producer stamped no tenant. Rendering it as a named scope rather than passing it
 * through says that plainly; these are the items no tenant can see and therefore the
 * ones nobody is watching.
 */
export function tenantLabel(t: Translate, tenantId: string, platformScope: string): string {
  if (!tenantId) return t(`${I18N_ROOT}.TENANT_UNKNOWN`);
  if (tenantId === platformScope) return t(`${I18N_ROOT}.TENANT_PLATFORM`);
  return tenantId;
}
