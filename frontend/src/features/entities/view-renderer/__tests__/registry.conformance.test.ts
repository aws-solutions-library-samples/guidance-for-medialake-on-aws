/**
 * Conformance gate: the component registry's keys MUST equal the contract's
 * component enum, BOTH directions.
 *
 * `contracts/` is not importable from `frontend/src` — tsconfig and Vite expose
 * only `@/*` and `@workflow/*` — so the schema is read off disk. `findContract()`
 * follows `shared/types/__tests__/health.test.ts` exactly, including its two
 * recorded pitfalls: `import.meta.url` is unusable here (under jsdom it resolves
 * to an `http://localhost` URL that `readFileSync` rejects) and `process` is
 * imported explicitly because frontend source is linted with browser globals.
 * Walking up from `process.cwd()` makes the test pass from `frontend/` or the
 * repo root. No copied artifact, no parity file.
 *
 * **Recorded limit — the original requirement says "CI conformance gate".** There is no
 * `.github/workflows/` in this repo at all, and neither `cicd/medialake.yaml` nor
 * `cicd/medialake-cleanup.yaml` invokes `pnpm test` / `vitest` / `pnpm check`:
 * frontend tests are not run by CI today. Every existing conformance-style test
 * (`workflow-canvas/__tests__/conditionalBranchConformance.test.ts`,
 * `authorization/__tests__/backendParity.test.ts`) is a local vitest file for the
 * same reason. So this gates *when the suite runs*; wiring frontend tests into
 * `cicd/medialake.yaml` is a separate platform change that would surface every
 * currently-unrun failure (including the known-red `templates` i18n test) and is
 * deliberately out of scope here.
 */

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
// Imported explicitly rather than relying on a global: frontend source is linted
// with a browser environment, where `process` is legitimately undefined.
import process from 'node:process';
import { describe, expect, it } from 'vitest';

import { COMPONENT_KEYS, COMPONENT_REGISTRY, resolveComponent } from '../registry';

const CONTRACT_PATH = 'contracts/entity-view-definition/view-definition.schema.json';

/**
 * Locate the contract by walking up from the working directory.
 *
 * See the module doc for why `import.meta.url` is not used.
 */
function findContract(): string {
  let dir = process.cwd();
  for (let depth = 0; depth < 6; depth += 1) {
    const candidate = join(dir, CONTRACT_PATH);
    if (existsSync(candidate)) return candidate;
    dir = dirname(dir);
  }
  throw new Error(`${CONTRACT_PATH} not found above ` + process.cwd());
}

interface ViewDefinitionSchema {
  $defs: {
    section: {
      properties: {
        component: { enum: string[] };
      };
    };
  };
}

const schema = JSON.parse(readFileSync(findContract(), 'utf8')) as ViewDefinitionSchema;
const contractKeys = schema.$defs.section.properties.component.enum;

describe('component registry conformance', () => {
  it('the contract enum is non-empty (guards a silently mis-read schema)', () => {
    expect(contractKeys.length).toBeGreaterThan(0);
  });

  it('registry keys equal the contract component enum', () => {
    expect(Object.keys(COMPONENT_REGISTRY).sort()).toEqual([...contractKeys].sort());
  });

  it('no contract component is missing from the registry', () => {
    const missing = contractKeys.filter((key) => !(key in COMPONENT_REGISTRY));
    expect(missing).toEqual([]);
  });

  it('no registry key is absent from the contract (no extra keys)', () => {
    const extra = COMPONENT_KEYS.filter((key) => !contractKeys.includes(key));
    expect(extra).toEqual([]);
  });

  it('every registered key resolves to a real component', () => {
    for (const key of contractKeys) {
      expect(typeof resolveComponent(key)).toBe('function');
    }
  });

  /**
   * The gate must fail on a missing key AND on an extra key — a one-directional
   * subset check would pass a registry that quietly grew a key the contract does
   * not admit. Proven against the same comparison the real rows use, so this
   * cannot drift away from them.
   */
  it('the comparison detects a missing key', () => {
    const withoutOne = Object.keys(COMPONENT_REGISTRY)
      .filter((key) => key !== contractKeys[0])
      .sort();
    expect(withoutOne).not.toEqual([...contractKeys].sort());
  });

  it('the comparison detects an extra key', () => {
    const withExtra = [...Object.keys(COMPONENT_REGISTRY), 'not-a-real-component'].sort();
    expect(withExtra).not.toEqual([...contractKeys].sort());
  });
});
