/**
 * The error-code catalog, and the two drift guards that make it worth having.
 *
 * The load-bearing test is `every code the backend can raise has an explanation`: it
 * parses the Python catalog, so a new `TEMPLATE-NNN` shipped without a translation
 * fails here rather than rendering as a bare identifier on a job row — which is the
 * exact state this catalog was added to fix, and a state nothing else detects.
 */

import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import {
  ERROR_CODE_DOMAINS,
  EXPLAINED_PLATFORM_CODES,
  PLATFORM_ERROR_CODES,
  TEMPLATE_ERROR_CODES,
  errorCodeDomain,
  errorCodeExplanationKey,
} from '../errorCodes';
import { toKeySegment } from '@/i18n/keySegment';

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = join(here, '..', '..', '..', '..', '..', '..');

function loadLocale(locale: string): Record<string, Record<string, Record<string, string>>> {
  return JSON.parse(
    readFileSync(join(repoRoot, 'frontend/src/i18n/locales', locale, 'templates.json'), 'utf8')
  );
}

/** Every `TEMPLATE-NNN` the backend's own catalog defines. */
function backendTemplateCodes(): string[] {
  const source = readFileSync(join(repoRoot, 'backend/src/templates/domain/errors.py'), 'utf8');
  return [...new Set(source.match(/TEMPLATE-\d{3}/g) ?? [])].sort();
}

/**
 * Every code the *generated* catalog declares, read off the file rather than imported.
 *
 * Reading the source is the point: `PLATFORM_ERROR_CODES` is derived from the same
 * module the production code imports, so comparing the two to each other would compare a
 * value with itself. Parsing the file makes the generator's output the authority, the
 * way `backendTemplateCodes` makes `errors.py` the authority.
 */
function generatedPlatformCodes(): string[] {
  const source = readFileSync(join(repoRoot, 'frontend/src/shared/api/errorCodes.ts'), 'utf8');
  return [...new Set(source.match(/^ {2}([A-Z][A-Z0-9_]+): '/gm) ?? [])]
    .map((line) => line.trim().replace(/: '$/, ''))
    .sort();
}

describe('resolving a code to an explanation', () => {
  it('explains a code this service owns', () => {
    expect(errorCodeExplanationKey('TEMPLATE-014')).toBe('templates:ERROR_CODES.CODE.TEMPLATE_014');
  });

  it('explains a foreign code by naming the service, not by guessing the code', () => {
    // Those catalogs are open and not this feature's to keep in sync. Naming the
    // refuser is true and stays true; per-code text for them would be invented.
    expect(errorCodeExplanationKey('PIPE_009')).toBe('templates:ERROR_CODES.DOMAIN.PIPELINES');
    expect(errorCodeExplanationKey('SCHEMA-004')).toBe('templates:ERROR_CODES.DOMAIN.SCHEMA');
    expect(errorCodeExplanationKey('PROMPTS-005')).toBe('templates:ERROR_CODES.DOMAIN.PROMPTS');
  });

  it('explains a platform-wide code from the generated catalog', () => {
    // The generated file existed but was imported nowhere, so a `CONFLICT` or a
    // `FORBIDDEN` on a job row rendered as a bare identifier. These are safe to explain
    // per-code because the set is machine-derived from the backend's exception classes.
    expect(errorCodeExplanationKey('CONFLICT')).toBe('templates:ERROR_CODES.GENERIC.CONFLICT');
    expect(errorCodeExplanationKey('FORBIDDEN')).toBe('templates:ERROR_CODES.GENERIC.FORBIDDEN');
    expect(errorCodeExplanationKey('UPSTREAM_TIMEOUT')).toBe(
      'templates:ERROR_CODES.GENERIC.UPSTREAM_TIMEOUT'
    );
  });

  it('prefers this service’s own code over a platform code of the same name', () => {
    // The two sets are disjoint today. This pins the precedence so that if a future
    // generated code ever collided with a `TEMPLATE-` id, the owned explanation — the
    // more specific one — still wins rather than the answer depending on set order.
    expect(errorCodeExplanationKey('TEMPLATE-018')).toBe('templates:ERROR_CODES.CODE.TEMPLATE_018');
  });

  it('falls back to the service line for an unrecognized TEMPLATE code', () => {
    // A code from a newer deployment. "The templates service refused this" is still
    // true, and still more use to a reader than a bare identifier.
    expect(errorCodeExplanationKey('TEMPLATE-099')).toBe('templates:ERROR_CODES.DOMAIN.TEMPLATES');
  });

  it('returns null for a code it cannot place, so the row keeps the raw detail', () => {
    // A catalog that answered anyway would replace the only handle support has with a
    // sentence that says nothing.
    expect(errorCodeExplanationKey('WEIRD-1')).toBeNull();
    expect(errorCodeExplanationKey('NOT_A_REAL_CODE')).toBeNull();
  });

  it('returns null for an absent code rather than throwing', () => {
    // A successful row has no code at all, and this runs on every row.
    expect(errorCodeExplanationKey(undefined)).toBeNull();
    expect(errorCodeExplanationKey(null)).toBeNull();
    expect(errorCodeExplanationKey('')).toBeNull();
  });

  it('is case-insensitive on the way in', () => {
    expect(errorCodeExplanationKey('template-014')).toBe('templates:ERROR_CODES.CODE.TEMPLATE_014');
  });
});

describe('a bare HTTP status', () => {
  // The import engine records `http_<status>` when a destination's response carries no
  // error envelope it can read. It is the catch-all for every refusal that is not a Media
  // Lake error body — an API Gateway 403 from the authorizer, an unmatched-route 404, a raw
  // 502 — and it matched nothing, so the most opaque failures were the least explained.

  it('is explained through the platform code it stands for', () => {
    expect(errorCodeExplanationKey('http_403')).toBe('templates:ERROR_CODES.GENERIC.FORBIDDEN');
    expect(errorCodeExplanationKey('http_404')).toBe('templates:ERROR_CODES.GENERIC.NOT_FOUND');
    expect(errorCodeExplanationKey('http_502')).toBe(
      'templates:ERROR_CODES.GENERIC.UPSTREAM_ERROR'
    );
    expect(errorCodeExplanationKey('http_504')).toBe(
      'templates:ERROR_CODES.GENERIC.UPSTREAM_TIMEOUT'
    );
  });

  it('is case-insensitive, like every other tier', () => {
    expect(errorCodeExplanationKey('HTTP_403')).toBe('templates:ERROR_CODES.GENERIC.FORBIDDEN');
  });

  it('resolves only to codes that exist in the one catalog', () => {
    // Every target must be a real member, or the key points at a translation that cannot
    // exist. This is what makes "no new translations" true rather than hopeful.
    for (const status of [400, 401, 403, 404, 405, 409, 413, 422, 429, 500, 502, 503, 504]) {
      const key = errorCodeExplanationKey(`http_${status}`);
      expect(key, `http_${status} is unexplained`).not.toBeNull();
      const code = String(key).replace('templates:ERROR_CODES.GENERIC.', '');
      expect(PLATFORM_ERROR_CODES, `http_${status} maps to ${code}`).toContain(code);
    }
  });

  it('returns null for a status it has no code for, rather than guessing', () => {
    expect(errorCodeExplanationKey('http_418')).toBeNull();
    expect(errorCodeExplanationKey('http_599')).toBeNull();
  });

  it('is not confused by something merely starting with http', () => {
    expect(errorCodeExplanationKey('http_')).toBeNull();
    expect(errorCodeExplanationKey('http_40')).toBeNull();
    expect(errorCodeExplanationKey('http_4033')).toBeNull();
    expect(errorCodeExplanationKey('httpish_403')).toBeNull();
  });
});

describe('attributing a code to a service', () => {
  it('reads the prefix', () => {
    expect(errorCodeDomain('TEMPLATE-001')).toBe('templates');
    expect(errorCodeDomain('PIPE_003')).toBe('pipelines');
    expect(errorCodeDomain('PROMPTS-001')).toBe('prompts');
    expect(errorCodeDomain('SCHEMA-006')).toBe('schema');
  });

  it('answers `unknown` rather than picking a service at random', () => {
    expect(errorCodeDomain('http_409')).toBe('unknown');
    expect(errorCodeDomain(undefined)).toBe('unknown');
  });
});

describe('drift against the backend catalog', () => {
  it('covers every code the backend defines', () => {
    // Parses `errors.py`, so a new refusal cannot ship without a sentence explaining
    // it. The reverse direction is deliberately not asserted: TEMPLATE-024 is recorded
    // by the import worker and has no exception class, so the frontend set is a
    // superset by design.
    const catalogued: readonly string[] = TEMPLATE_ERROR_CODES;
    const missing = backendTemplateCodes().filter((code) => !catalogued.includes(code));
    expect(missing, `add these to TEMPLATE_ERROR_CODES and both locales: ${missing}`).toEqual([]);
  });

  it('includes the worker-recorded code that has no exception class', () => {
    // The code most in need of an explanation — it reaches a user on exactly one
    // surface, a job row — and the one a class-derived catalog would have missed.
    expect(TEMPLATE_ERROR_CODES).toContain('TEMPLATE-024');
  });

  it('has no duplicate entries', () => {
    expect(new Set(TEMPLATE_ERROR_CODES).size).toBe(TEMPLATE_ERROR_CODES.length);
  });
});

describe('drift against the generated platform catalog', () => {
  it('covers every code the generator emits', () => {
    // What makes the generated file load-bearing rather than decorative: it sat in the
    // tree imported by nothing, so nothing noticed it was there or that it was stale.
    // Now a backend exception class added without a translation fails here.
    const missing = generatedPlatformCodes().filter((code) => !PLATFORM_ERROR_CODES.includes(code));
    expect(missing, `regenerate and translate: ${missing}`).toEqual([]);
  });

  it('reads a non-empty catalog', () => {
    // Both sides of the comparison above are derived, so an empty parse would make the
    // guard vacuously pass — the failure mode of every drift test that reads a file.
    expect(generatedPlatformCodes().length).toBeGreaterThan(20);
  });

  it('does not collide with the prefix-attributed catalogs', () => {
    // The three tiers are disjoint by construction. A generated code that started with
    // `PIPE_` or `SCHEMA-` would be attributed to another service instead of explained.
    const colliding = PLATFORM_ERROR_CODES.filter((code) => errorCodeDomain(code) !== 'unknown');
    expect(colliding).toEqual([]);
  });
});

describe('translations ship for both locales', () => {
  for (const locale of ['en', 'fr']) {
    it(`explains every catalogued code in ${locale}`, () => {
      const codes = loadLocale(locale).ERROR_CODES.CODE;
      for (const code of TEMPLATE_ERROR_CODES) {
        expect(codes[toKeySegment(code)], `${locale} is missing ${code}`).toBeTruthy();
      }
    });

    it(`names every service in ${locale}`, () => {
      const domains = loadLocale(locale).ERROR_CODES.DOMAIN;
      for (const domain of ERROR_CODE_DOMAINS) {
        expect(domains[toKeySegment(domain)], `${locale} is missing ${domain}`).toBeTruthy();
      }
    });

    it(`explains every code it claims to explain in ${locale}`, () => {
      const generic = loadLocale(locale).ERROR_CODES.GENERIC;
      for (const code of EXPLAINED_PLATFORM_CODES) {
        expect(generic[toKeySegment(code)], `${locale} is missing ${code}`).toBeTruthy();
      }
    });

    it(`carries no leftover platform entries in ${locale}`, () => {
      // Two-way: text for a code no longer explained is dead weight that reads as
      // coverage, and text for a code that is not in the catalog at all is invented.
      // Keys are SCREAMING_SNAKE_CASE; the catalog holds raw codes.
      const known = EXPLAINED_PLATFORM_CODES.map(toKeySegment);
      const extra = Object.keys(loadLocale(locale).ERROR_CODES.GENERIC).filter(
        (code) => !known.includes(code)
      );
      expect(extra).toEqual([]);
    });

    it(`carries no leftover entries in ${locale}`, () => {
      // A translation for a code no longer in the catalog is dead weight that reads as
      // coverage. Asserted per locale so a removal has to happen in both.
      // Keys are SCREAMING_SNAKE_CASE; the catalog holds raw codes.
      const catalogued = TEMPLATE_ERROR_CODES.map(toKeySegment);
      const extra = Object.keys(loadLocale(locale).ERROR_CODES.CODE).filter(
        (code) => !catalogued.includes(code)
      );
      expect(extra).toEqual([]);
    });
  }
});
