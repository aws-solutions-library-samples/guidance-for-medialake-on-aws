/**
 * Single-Gating-Path Guardrail
 *
 * The affordance-parity framework is the **single shared way** to gate a console
 * surface: new UI consumes the primitives exported from `@/authorization`
 * (`usePermission`, `PermissionGate`, `RequirePermission`, `<Can>`, domain
 * hooks) rather than re-deriving permissions from raw claims/tokens or
 * hand-rolling `scopes.includes(...)`. This architecture test scans the
 * frontend source and FAILS if a file OUTSIDE `frontend/src/authorization/`:
 *
 *  1. decodes the `custom:permissions` claim, or
 *  2. builds its own CASL ability (`AbilityBuilder` / `createMongoAbility` /
 *     `defineAllRules` / `definePermissionSetRules`), or
 *  3. gates on raw scopes (`.scopes.includes(...)`, `.scopes.some(...)`).
 *
 * The sanctioned decode/parse sites live inside `authorization/` (the mapper and
 * the rule translator) and `usePermission().hasScope` is the sanctioned scope
 * read — both are exempt because they ARE the framework.
 *
 * Mirrors the repo's existing source-scan guardrail pattern
 * (the sole-IdP reference scan in `features/auth/__tests__/`).
 */

import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
// __dirname = frontend/src/authorization/__tests__
// → frontend/src/authorization
//   ../.. → frontend/src
const FRONTEND_SRC = path.resolve(__dirname, '../..');
const FRONTEND_ROOT = path.resolve(FRONTEND_SRC, '..');
const AUTHORIZATION_DIR = path.resolve(__dirname, '..'); // frontend/src/authorization

/**
 * Gating anti-patterns. Each entry is a labelled regex; a hit in a
 * non-authorization, non-test source file is a violation.
 */
const FORBIDDEN_PATTERNS: Array<{ label: string; re: RegExp }> = [
  { label: 'decodes custom:permissions claim', re: /custom:permissions/ },
  { label: 'builds its own CASL ability (AbilityBuilder)', re: /\bAbilityBuilder\b/ },
  { label: 'builds its own CASL ability (createMongoAbility)', re: /\bcreateMongoAbility\b/ },
  { label: 'reimplements the rule translator', re: /\bdefine(All|PermissionSet)Rules\b/ },
  { label: 'gates on raw scopes (.scopes.includes)', re: /\.scopes\s*[?.]*\.includes\s*\(/ },
  { label: 'gates on raw scopes (.scopes.some)', re: /\.scopes\s*[?.]*\.some\s*\(/ },
];

/**
 * Strips line comments and block comments so that a mention of a
 * forbidden pattern in documentation (e.g. a JSDoc note that authorization uses
 * `custom:permissions`) is NOT flagged — only real gating CODE is a violation.
 * Deliberately simple: it does not parse strings, which is fine because the
 * forbidden patterns are code identifiers, not user-facing string literals.
 */
function stripComments(source: string): string {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, '') // block comments
    .replace(/(^|[^:])\/\/.*$/gm, '$1'); // line comments (avoid matching http://)
}

/** Recursively collect .ts/.tsx source files, skipping tests + generated dirs. */
function findSourceFiles(dir: string, results: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (['node_modules', 'dist', 'build', '__tests__'].includes(entry.name)) continue;
      findSourceFiles(fullPath, results);
    } else if (entry.isFile() && /\.(ts|tsx)$/.test(entry.name)) {
      // Skip test / story files (they exercise internals deliberately).
      if (/\.(test|spec|stories)\.(ts|tsx)$/.test(entry.name)) continue;
      // The authorization module IS the framework — it is the sanctioned home
      // for claim decode + ability construction.
      if (fullPath.startsWith(AUTHORIZATION_DIR + path.sep)) continue;
      results.push(fullPath);
    }
  }
  return results;
}

describe('Single gating path — no re-implemented permission checks outside authorization/', () => {
  it('no console surface decodes claims, builds an ability, or gates on raw scopes', () => {
    const files = findSourceFiles(FRONTEND_SRC);
    const violations: string[] = [];

    for (const file of files) {
      const contents = stripComments(fs.readFileSync(file, 'utf8'));
      for (const { label, re } of FORBIDDEN_PATTERNS) {
        if (re.test(contents)) {
          violations.push(`  - ${path.relative(FRONTEND_ROOT, file)} → ${label}`);
        }
      }
    }

    expect(
      violations,
      `Gating must go through @/authorization primitives (usePermission / PermissionGate / ` +
        `RequirePermission / <Can> / domain hooks). Offenders:\n${violations.join('\n')}`
    ).toEqual([]);
  });

  it('scans a non-trivial number of files (guard against a broken walk)', () => {
    // Sanity: if the directory walk silently returned nothing, the test above
    // would vacuously pass. Assert we actually scanned the tree.
    expect(findSourceFiles(FRONTEND_SRC).length).toBeGreaterThan(100);
  });
});
