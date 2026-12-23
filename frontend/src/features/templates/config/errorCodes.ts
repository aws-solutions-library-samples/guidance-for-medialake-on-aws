/**
 * Domain error codes, translated into something a person can act on.
 *
 * A job row carries the code the failing service returned plus that service's own
 * message — `TEMPLATE-024 · create returned 409 without a resource id`. Both are
 * true and neither says what to do about it, so the row was jargon: the code is an
 * internal reference and the message describes the mechanism, not the remedy.
 *
 * Two kinds of entry, because the two have different failure modes:
 *
 * 1. **Codes this service owns** (`TEMPLATE-NNN`) get a per-code explanation. The set
 *    is closed and lives in `backend/src/templates/domain/errors.py`, so a guard test
 *    parses that file and fails when a new code ships without one — otherwise a new
 *    refusal silently renders as jargon again, which is the state this file fixes.
 * 2. **Codes another service owns** (`PIPE_*`, `SCHEMA-*`, `PROMPTS-*`) get an
 *    explanation keyed on the *domain*, not the code. Deliberately: those catalogs are
 *    open, they are not this feature's to keep in sync, and inventing per-code text for
 *    them would mean shipping guesses that drift. Naming which service refused is the
 *    part a user actually needs — the destination's own message carries the specifics,
 *    and story #4 made sure it is present.
 * 3. **Platform-wide codes** (`CONFLICT`, `FORBIDDEN`, `UPSTREAM_TIMEOUT`, …) get a
 *    per-code explanation, and the set is *generated*: `ErrorCode` in
 *    `@/shared/api/errorCodes` is produced from the backend's exception classes by
 *    `scripts/generate-error-codes.py`. These are safe to explain per-code precisely
 *    because they are closed and machine-derived — the drift a hand-written copy would
 *    accumulate is the thing the generator removes. A guard test fails when a generated
 *    code has no translation, which is what makes the generated file load-bearing rather
 *    than decorative.
 *
 * Anything unrecognized falls through to the raw code plus message. A catalog that
 * swallowed an unknown code would hide the only identifier support has to work with.
 */

import { ErrorCode } from '@/shared/api/errorCodes';
import { toKeySegment } from '@/i18n/keySegment';

/** Which service a code came from. `unknown` is a real answer, not a failure. */
export type ErrorCodeDomain =
  'templates' | 'pipelines' | 'prompts' | 'schema' | 'entity-views' | 'unknown';

/**
 * Every code `templates` itself can record or raise.
 *
 * Kept as a flat list rather than derived from the i18n file so the *set* is asserted
 * in one place and the translations in another: a missing translation and a missing
 * code are different bugs with different fixes.
 */
export const TEMPLATE_ERROR_CODES = [
  'TEMPLATE-001',
  'TEMPLATE-002',
  'TEMPLATE-003',
  'TEMPLATE-004',
  'TEMPLATE-005',
  'TEMPLATE-006',
  'TEMPLATE-007',
  'TEMPLATE-008',
  'TEMPLATE-009',
  'TEMPLATE-010',
  'TEMPLATE-011',
  'TEMPLATE-012',
  'TEMPLATE-013',
  'TEMPLATE-014',
  'TEMPLATE-015',
  'TEMPLATE-016',
  'TEMPLATE-017',
  'TEMPLATE-018',
  'TEMPLATE-019',
  'TEMPLATE-020',
  'TEMPLATE-021',
  'TEMPLATE-022',
  'TEMPLATE-023',
  // Recorded by the import worker rather than raised as an exception, so it
  // has no class in `errors.py`. It reaches a user on exactly one surface — a job
  // row — which makes it the code most in need of an explanation, and the one a
  // class-derived catalog would have missed.
  'TEMPLATE-024',
  'TEMPLATE-025',
  'TEMPLATE-026',
  // Recorded by the import worker, like TEMPLATE-024, and for a closely related
  // reason: it is the code that stops a *cascade* being reported as a broken
  // manifest. A resource whose declared dependency failed has nothing to point at,
  // and saying "the manifest is not valid · declare a depends_on" sends the reader
  // to fix a package with no fault in it.
  'TEMPLATE-027',
  // Also worker-recorded. Import is idempotent per (tenant, entry, logical id), so a
  // re-import adopts what the tenant already runs; this is the one case with no honest
  // converging answer — they run a *different* version, and re-importing would make a
  // second independent copy. Updating in place is the update planner's job, reached from
  // the job that created the resource (`POST .../imports/{id}/update`), which is where
  // this refusal should send a reader.
  'TEMPLATE-028',
  // Raised at *publish*, so it reaches an author through the authoring API rather than a
  // job row. Explained here anyway because the publish surface renders the same catalog,
  // and this refusal is the least self-evident one the service has: the manifest is
  // well-formed and the fault is its relationship to a release that already shipped.
  'TEMPLATE-029',
  // Worker-recorded, and the only code that is nobody's fault. The artifact store and
  // the catalog row disagree about what a published release contains, so no author edit
  // and no retry helps — which is exactly why it must not read as a destination refusal.
  'TEMPLATE-030',
  // Raised on a catalog listing when a pagination cursor is replayed under a
  // different sort or order than it was minted with. A stale position means
  // nothing under a new ordering, so the server refuses rather than serving a
  // silently wrong page — the remedy is simply to restart the listing.
  'TEMPLATE-031',
  // The package's own name-collision refusal, authored as 029 on a feature branch and
  // renumbered on merge because the trunk had independently allocated 029-031. Recorded per
  // resource on a job item: a dependent in the same plan references this resource by NAME, so
  // the engine's usual rename would leave that dependent bound to a pre-existing resource the
  // package never created. Refused instead of silently rebinding.
  'TEMPLATE-032',
  // Shared installations. 033: the install cannot run because a shared resource cannot
  // satisfy every installed entry's accepted versions (or a resource no template manages
  // holds its identity) — the preview names the blocker and the release that clears it.
  'TEMPLATE-033',
  // A shared resource this install must create or upgrade is being changed by another job.
  'TEMPLATE-034',
  // Publish: a minor or patch release breaks its predecessor's public contract.
  'TEMPLATE-035',
  // The import needs a self-hosted model it cannot install: a platform administrator is
  // needed, no release is in range, an installation needs repair, or two resources need
  // it at ranges no version satisfies. Refused before a job exists.
  'TEMPLATE-036',
  // Worker-recorded: a resource stays off because a model it needs did not become ready.
  'TEMPLATE-037',
] as const;

export type TemplateErrorCode = (typeof TEMPLATE_ERROR_CODES)[number];

const TEMPLATE_CODES: ReadonlySet<string> = new Set(TEMPLATE_ERROR_CODES);

/**
 * Prefix → owning service.
 *
 * Prefixes, not exhaustive code lists, for the reason in the file header. Ordered
 * longest-first is unnecessary here because no prefix is a prefix of another; if that
 * ever changes this must become an ordered scan.
 */
const DOMAIN_PREFIXES: ReadonlyArray<readonly [string, ErrorCodeDomain]> = [
  ['TEMPLATE-', 'templates'],
  ['PIPE_', 'pipelines'],
  ['PROMPTS-', 'prompts'],
  ['SCHEMA-', 'schema'],
  // Entity-view seeds. Without the prefix the destination's own
  // refusals (`ENTITYVIEW-005` on a platform-scope write, `ENTITYVIEW-002` on an
  // unknown type) resolve to `unknown` and the import row renders a bare code —
  // the `errorCodes.domain.entity-views` line exists to be reachable from here.
  ['ENTITYVIEW-', 'entity-views'],
];

/**
 * Every domain a code can resolve to, `unknown` excluded — derived from
 * {@link DOMAIN_PREFIXES} rather than restated.
 *
 * Exported for the locale guard. That test held its own hardcoded list, so adding
 * `entity-views` above satisfied the type checker and made
 * `ERROR_CODES.DOMAIN.ENTITY_VIEWS` reachable while the test still asserted only the
 * four older domains. The copy was never written, and an `ENTITYVIEW-010` import
 * failure rendered that raw key on screen. Deriving the list means a new prefix fails
 * the locale test until its copy exists.
 */
export const ERROR_CODE_DOMAINS: readonly ErrorCodeDomain[] = Object.freeze([
  ...new Set(DOMAIN_PREFIXES.map(([, domain]) => domain)),
]);

/** Which service issued `code`. */
export function errorCodeDomain(code: string | null | undefined): ErrorCodeDomain {
  if (!code) return 'unknown';
  const upper = code.toUpperCase();
  for (const [prefix, domain] of DOMAIN_PREFIXES) {
    if (upper.startsWith(prefix)) return domain;
  }
  return 'unknown';
}

/**
 * Platform-wide codes, generated from the backend's exception classes and its constant
 * catalog — the one backend error-code vocabulary.
 *
 * A `Set` of the *values*, not the keys: `ErrorCode` maps each name to an identical
 * string today, and reading values means a generator that ever stops making them
 * identical does not silently break lookup.
 */
const PLATFORM_CODES: ReadonlySet<string> = new Set(Object.values(ErrorCode));

/** Every platform code, for the guard tests that pin this file to the generator. */
export const PLATFORM_ERROR_CODES: readonly string[] = Object.freeze([...PLATFORM_CODES].sort());

/**
 * Platform codes this surface deliberately does **not** explain.
 *
 * The catalog is the whole backend vocabulary, and most of it belongs to domains a
 * template import never talks to: its destinations are pipelines, prompts, nodes, agents,
 * schemas and skills, so a `REVIEW_CLOSED` or a `MAX_WIDGETS_EXCEEDED` cannot reach a job
 * row. Writing text for those would invent an explanation for something that cannot happen
 * here, and the two-way locale guard would then hold the invention in place.
 *
 * An explicit list rather than a filter, because the point is to force a decision: a new
 * backend code must be either explained or listed here, and the guard fails until someone
 * chooses.
 */
const UNEXPLAINED_PLATFORM_CODES: ReadonlySet<string> = new Set([
  // Review service — a closed set for review workflows.
  'REVIEW_NOT_FOUND',
  'REVIEW_TYPE_NOT_FOUND',
  'REVIEW_ALREADY_DECIDED',
  'REVIEW_CLOSED',
  'DUPLICATE_REVIEW',
  'SELF_REVIEW_FORBIDDEN',
  'NO_VALID_REVIEWERS',
  'INVALID_DECISION',
  'CHECKLIST_INCOMPLETE',
  'NOT_ASSIGNED',
  'QUEUE_NOT_FOUND',
  'TIMEOUT_EXPIRED',
  'INVALID_TRANSITION',
  'LIMIT_EXCEEDED',
  // Assets and search.
  'ASSET_NOT_FOUND',
  'ASSET_DELETED',
  'SEARCH_UNAVAILABLE',
  // Dashboards.
  'INVALID_LAYOUT',
  'MAX_WIDGETS_EXCEEDED',
  'MAX_DASHBOARDS_EXCEEDED',
  // Client-request plumbing, which cannot describe a resource that failed to import.
  'INVALID_PAGINATION_TOKEN',
  'IDEMPOTENCY_CONFLICT',
  'VERSION_CONFLICT',
  // Session codes. A job row is read long after the request that made it, so "your
  // session expired" would describe the wrong moment.
  'INVALID_TOKEN',
  'INVALID_API_KEY',
  'CIRCUIT_BREAKER_OPEN',
]);

/** The codes this surface explains per-code, for the locale guard tests. */
export const EXPLAINED_PLATFORM_CODES: readonly string[] = Object.freeze(
  PLATFORM_ERROR_CODES.filter((code) => !UNEXPLAINED_PLATFORM_CODES.has(code))
);

/**
 * The platform code a bare HTTP status stands for.
 *
 * The import engine records `http_<status>` when a destination's response carries no error
 * envelope it can read — `destinations.py` does
 * `code=_error_code(payload) or f"http_{status}"`. That is the catch-all for every refusal
 * that is *not* a Media Lake error body: an API Gateway 403 from the authorizer (whose body
 * uses a capital `Message`, which the parser misses), an unmatched-route 404, a raw 502.
 * Exactly the failures a reader finds most opaque, and they matched nothing here.
 *
 * Mapped onto the generated code names rather than routed through the API client's
 * `STATUS_TO_ERROR_CODE`, so every target is a member of the one catalog and already
 * carries EN and FR text. No new translations.
 *
 * Deliberately not fixed backend-side by recording `FORBIDDEN` instead of `http_403`: the
 * status is the more precise fact — 502 and 503 would collapse to one code — and it still
 * renders in mono beside the explanation, which is what support works from.
 */
const CODE_FOR_HTTP_STATUS: Readonly<Record<string, string>> = {
  '400': 'VALIDATION_ERROR',
  '401': 'UNAUTHORIZED',
  '403': 'FORBIDDEN',
  '404': 'NOT_FOUND',
  '405': 'METHOD_NOT_ALLOWED',
  '409': 'CONFLICT',
  '413': 'PAYLOAD_TOO_LARGE',
  '422': 'UNPROCESSABLE_ENTITY',
  '429': 'RATE_LIMITED',
  '500': 'INTERNAL_ERROR',
  '502': 'UPSTREAM_ERROR',
  '503': 'SERVICE_UNAVAILABLE',
  '504': 'UPSTREAM_TIMEOUT',
};

/** `http_403` → `FORBIDDEN`, or `null` for anything that is not an `http_<status>`. */
function platformCodeForHttpCode(upper: string): string | null {
  const match = /^HTTP_(\d{3})$/.exec(upper);
  if (match === null) return null;
  return CODE_FOR_HTTP_STATUS[match[1]] ?? null;
}

/**
 * The i18n key explaining `code`, or `null` when there is nothing to add.
 *
 * Returning `null` rather than a fallback key is what keeps the caller honest: the row
 * has to decide what to render when the catalog has no answer, and a key that resolves
 * to "An error occurred" would be a sentence that replaces information with noise.
 *
 * Four tiers, most specific first. The first three are disjoint by construction — no
 * generated platform code starts with any of the `DOMAIN_PREFIXES` — so their order is for
 * readability rather than to break ties. The fourth normalises a bare HTTP status onto a
 * platform code and so reuses the third tier's text.
 */
export function errorCodeExplanationKey(code: string | null | undefined): string | null {
  if (!code) return null;
  const upper = code.toUpperCase();
  if (TEMPLATE_CODES.has(upper)) return `templates:ERROR_CODES.CODE.${toKeySegment(upper)}`;
  if (PLATFORM_CODES.has(upper) && !UNEXPLAINED_PLATFORM_CODES.has(upper)) {
    return `templates:ERROR_CODES.GENERIC.${toKeySegment(upper)}`;
  }

  const domain = errorCodeDomain(upper);
  if (domain !== 'unknown') {
    // A `TEMPLATE-` code that is not in the closed set is a code from a newer
    // deployment. It gets the service-level line rather than nothing, because "the
    // templates service refused this" is still true and still more use than a bare id.
    return `templates:ERROR_CODES.DOMAIN.${toKeySegment(domain)}`;
  }

  const fromStatus = platformCodeForHttpCode(upper);
  if (fromStatus !== null && !UNEXPLAINED_PLATFORM_CODES.has(fromStatus)) {
    return `templates:ERROR_CODES.GENERIC.${toKeySegment(fromStatus)}`;
  }
  return null;
}
