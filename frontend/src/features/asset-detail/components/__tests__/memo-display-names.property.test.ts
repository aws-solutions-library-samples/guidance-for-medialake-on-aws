/**
 * React.memo Display Name Property Tests
 *
 * Property-based tests using fast-check to verify that React.memo wrapped
 * components preserve their display names, ensuring correct identification
 * in React DevTools.
 *
 * React.memo display name
 *
 * Note: Vite's SSR transform may append a numeric suffix to function names
 * (e.g., "LeftMetadataPanel2") to avoid collisions with import bindings.
 * The test accounts for this by verifying the name starts with the expected
 * component name and matches the pattern `ComponentName` or `ComponentName\d+`.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

import { LeftMetadataPanel } from '../panels/LeftMetadataPanel';
import { RightMetadataPanel } from '../panels/RightMetadataPanel';
import { PlayerContainer } from '../players/PlayerContainer';
import { AssetDetailHeader } from '../header/AssetDetailHeader';

/**
 * Component entry: maps a memo-wrapped component to its expected display name.
 */
interface MemoComponentEntry {
  /** The memo-wrapped component object */
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  component: any;
  /** The expected display name of the inner function */
  expectedName: string;
}

/**
 * All memo-wrapped Asset Detail child components that must preserve their
 * display names.
 */
const MEMO_COMPONENTS: MemoComponentEntry[] = [
  { component: LeftMetadataPanel, expectedName: 'LeftMetadataPanel' },
  { component: RightMetadataPanel, expectedName: 'RightMetadataPanel' },
  { component: PlayerContainer, expectedName: 'PlayerContainer' },
  { component: AssetDetailHeader, expectedName: 'AssetDetailHeader' },
];

/**
 * Checks that a function name matches the expected component name.
 * Vite's SSR transform may append a numeric suffix (e.g., "Foo2"),
 * so we accept both "Foo" and "Foo\d+" as valid matches.
 */
function nameMatchesComponent(actualName: string, expectedName: string): boolean {
  const pattern = new RegExp(`^${expectedName}\\d*$`);
  return pattern.test(actualName);
}

describe('React.memo Display Name Property Tests', () => {
  /**
   * React.memo display name
   *
   * For any component wrapped with React.memo using a named function expression,
   * the resulting component's type.name SHALL match the original component name.
   * Vite may append a numeric suffix during transformation, which is acceptable.
   */
  it('memo-wrapped components should preserve display name via type.name', () => {
    fc.assert(
      fc.property(fc.constantFrom(...MEMO_COMPONENTS), (entry) => {
        const { component, expectedName } = entry;

        // React.memo wraps the component — the inner function is accessible via .type
        const innerName: string = component.type?.name ?? '';

        expect(
          nameMatchesComponent(innerName, expectedName),
          `Expected memo-wrapped component to have type.name matching "${expectedName}" ` +
            `(with optional Vite numeric suffix), but got "${innerName}". ` +
            `Ensure the component uses a named function expression ` +
            `inside memo(): memo(function ${expectedName}(...) { ... })`
        ).toBe(true);
      }),
      { numRuns: 100 }
    );
  });

  it('memo-wrapped components should be valid React.memo objects', () => {
    fc.assert(
      fc.property(fc.constantFrom(...MEMO_COMPONENTS), (entry) => {
        const { component, expectedName } = entry;

        // React.memo components have $$typeof Symbol and a type property
        expect(
          component.$$typeof,
          `${expectedName} should be a React.memo wrapper (has $$typeof)`
        ).toBeDefined();

        expect(
          component.type,
          `${expectedName} should have a type property pointing to the inner component`
        ).toBeDefined();

        expect(typeof component.type, `${expectedName}.type should be a function`).toBe('function');
      }),
      { numRuns: 100 }
    );
  });
});
