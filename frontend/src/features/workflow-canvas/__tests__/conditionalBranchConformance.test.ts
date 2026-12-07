/**
 * CB-8 TS/Python conformance test.
 *
 * Imports the SAME fixture file that the Python conformance test uses:
 *   extensions/nodes/conditional-branch/1.0.0/operator-conformance.json
 *
 * This proves the TypeScript `applyOperator` function agrees with the Python
 * `_apply_operator` on every case.  One source of truth, two test runners.
 *
 * ## Cross-tree import note
 * Vite/Vitest resolves `@/*` to `frontend/src/*`, so the fixtures file
 * (which lives outside `frontend/`) cannot be imported via the alias. We use
 * an explicit relative path instead:
 *   `../../../../../extensions/nodes/conditional-branch/1.0.0/operator-conformance.json`
 *
 * This path is calculated from __tests__/ upward to repo root (5 levels),
 * then back down to the extensions directory.  The path is intentionally
 * visible and documented here so future movers can update it in one place.
 *
 * Vitest supports JSON imports natively (via the `resolveJsonModule` /
 * `moduleResolution: "bundler"` tsconfig settings).
 *
 * Run with:
 *   cd frontend && pnpm test -- src/features/workflow-canvas/__tests__/conditionalBranchConformance.test.ts
 */

import { describe, it, expect } from 'vitest';
import { applyOperator } from '../utils/conditionalBranchOperators';

// Relative path from this file to the shared fixtures JSON.
// __tests__/ → workflow-canvas/ → features/ → src/ → frontend/ → repo-root/
//   → extensions/nodes/conditional-branch/1.0.0/
import fixtures from '../../../../../extensions/nodes/conditional-branch/1.0.0/operator-conformance.json';

// Sentinel expansion

/**
 * Expand special sentinel strings to their real values.
 * Matches the Python test's `_resolve_sentinel()` function.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any
function resolveSentinel(value: any): any {
  if (value === '__REPEAT_a_10000__') return 'a'.repeat(10_000);
  if (value === '__REPEAT_a_10001__') return 'a'.repeat(10_001);
  return value;
}

// Fixture type

interface Fixture {
  _comment?: string;
  operator: string;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  field_value: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  value: any;
  value_type: 'string' | 'number' | 'boolean' | null;
  expected: boolean;
}

// Tests

describe('conditionalBranch operator conformance (TS ↔ Python)', () => {
  (fixtures as Fixture[]).forEach((fixture, index) => {
    const label = fixture._comment
      ? fixture._comment
          .replace(/^=+\s*/, '')
          .replace(/\s*=+$/, '')
          .trim()
      : `fixture[${index}]: ${fixture.operator} | field=${JSON.stringify(fixture.field_value)} | value=${JSON.stringify(fixture.value)} | type=${fixture.value_type}`;

    it(label, () => {
      const fieldValue = resolveSentinel(fixture.field_value);
      const result = applyOperator(fieldValue, fixture.operator, fixture.value, fixture.value_type);
      expect(result).toBe(fixture.expected);
    });
  });
});
