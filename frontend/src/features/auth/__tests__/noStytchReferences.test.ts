/**
 * Zero-Stytch Regression Guard
 *
 * Cognito being the sole IdP is *verifiable by* the criterion:
 * "zero `@stytch/*` dependencies, imports, or `StytchAuthProvider` references
 * remain in the frontend." This is a fail-closed contract: any reintroduction of Stytch
 * means an alternative password store could exist, violating sole-IdP.
 *
 * This architecture test scans `frontend/src` and `frontend/package.json` and
 * fails if any Stytch reference reappears. It complements the provider-level
 * `identity_provider=COGNITO` assertion in `cognitoProvider.property.test.ts`.
 *
 * **Validates: Cognito is the sole IdP**
 */

import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
// __dirname = frontend/src/features/auth/__tests__ → up 4 → frontend/
const FRONTEND_ROOT = path.resolve(__dirname, '../../../..');
const FRONTEND_SRC = path.join(FRONTEND_ROOT, 'src');

// Case-insensitive: catches `@stytch/*`, `StytchAuthProvider`, `VITE_STYTCH_*`, etc.
const STYTCH_PATTERN = /stytch/i;

/**
 * Recursively collect source files under `dir`, skipping node_modules and
 * generated artifacts. Includes .ts/.tsx/.js/.jsx/.json.
 */
function findSourceFiles(dir: string, results: string[] = []): string[] {
  const entries = fs.readdirSync(dir, { withFileTypes: true });
  for (const entry of entries) {
    const fullPath = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name === 'node_modules' || entry.name === 'dist' || entry.name === 'build') {
        continue;
      }
      findSourceFiles(fullPath, results);
    } else if (entry.isFile() && /\.(ts|tsx|js|jsx|json)$/.test(entry.name)) {
      // Exclude this guard file itself (it necessarily contains the word).
      if (fullPath === __filename) continue;
      results.push(fullPath);
    }
  }
  return results;
}

// Walking every file in frontend/src is filesystem-bound; under a fully
// parallel `pnpm test:run` the default 5s budget is occasionally exceeded.
const SCAN_TIMEOUT_MS = 30_000;

describe('Cognito sole IdP — zero Stytch references', () => {
  it(
    'contains no Stytch references anywhere in frontend/src',
    () => {
      const files = findSourceFiles(FRONTEND_SRC);
      const offenders = files.filter((file) => {
        const contents = fs.readFileSync(file, 'utf8');
        return STYTCH_PATTERN.test(contents);
      });

      expect(
        offenders,
        `Found Stytch references (violates the sole-IdP contract):\n${offenders
          .map((f) => `  - ${path.relative(FRONTEND_ROOT, f)}`)
          .join('\n')}`
      ).toEqual([]);
    },
    SCAN_TIMEOUT_MS
  );

  it('declares no @stytch/* dependency in package.json', () => {
    const pkgPath = path.join(FRONTEND_ROOT, 'package.json');
    const pkg = JSON.parse(fs.readFileSync(pkgPath, 'utf8')) as {
      dependencies?: Record<string, string>;
      devDependencies?: Record<string, string>;
      peerDependencies?: Record<string, string>;
      optionalDependencies?: Record<string, string>;
    };

    const allDeps = {
      ...pkg.dependencies,
      ...pkg.devDependencies,
      ...pkg.peerDependencies,
      ...pkg.optionalDependencies,
    };

    const stytchDeps = Object.keys(allDeps).filter((name) => STYTCH_PATTERN.test(name));
    expect(stytchDeps, `Found Stytch dependencies: ${stytchDeps.join(', ')}`).toEqual([]);
  });
});
