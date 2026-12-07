import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { mapBackendPermission, RESOURCE_TO_SUBJECT } from '../permissionMapping';

/**
 * Frontend permission mapping round-trip
 */
describe('mapBackendPermission', () => {
  const knownResources = Object.keys(RESOURCE_TO_SUBJECT);

  // Arbitrary for non-empty strings without colons
  const noColonString = fc.stringMatching(/^[a-zA-Z0-9_.]+$/);

  it('returns non-null for any known resource with colon', () => {
    fc.assert(
      fc.property(fc.constantFrom(...knownResources), noColonString, (resource, action) => {
        const result = mapBackendPermission(`${resource}:${action}`);
        expect(result).not.toBeNull();
        expect(result!.subject).toBe(RESOURCE_TO_SUBJECT[resource]);
        expect(result!.action).toBe(action);
      }),
      { numRuns: 200 }
    );
  });

  it('returns null for strings without colon', () => {
    fc.assert(
      fc.property(noColonString, (s) => {
        expect(mapBackendPermission(s)).toBeNull();
      }),
      { numRuns: 200 }
    );
  });

  it('returns null for unknown resources', () => {
    fc.assert(
      fc.property(
        noColonString.filter((r) => !RESOURCE_TO_SUBJECT[r]),
        noColonString,
        (resource, action) => {
          expect(mapBackendPermission(`${resource}:${action}`)).toBeNull();
        }
      ),
      { numRuns: 200 }
    );
  });
});
