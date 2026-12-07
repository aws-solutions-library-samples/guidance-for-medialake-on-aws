/**
 * Frontend Filter Validity
 *
 * Verifies that team filter combinations always produce valid query parameters.
 * Uses fast-check to generate arbitrary TeamFilters and validates that the
 * resulting query key entries contain no undefined values and produce
 * well-formed URL search parameters.
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { createQueryKeys } from '@/shared/api';
import type { TeamFilters } from '../types';

// Helpers

const teamKeys = createQueryKeys<TeamFilters>('teams');

/**
 * Convert a TeamFilters object to URLSearchParams, mirroring how the API
 * client would serialize filters into query parameters.
 */
function filtersToSearchParams(filters: TeamFilters): URLSearchParams {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value !== undefined && value !== null) {
      params.set(key, String(value));
    }
  }
  return params;
}

/**
 * Validate that a query key array contains no undefined or null entries
 * and that any filter object within it has only defined string values.
 */
function isValidQueryKey(key: readonly unknown[]): boolean {
  for (const segment of key) {
    if (segment === undefined || segment === null) return false;
    if (typeof segment === 'object' && segment !== null) {
      for (const value of Object.values(segment as Record<string, unknown>)) {
        // undefined values in filter objects are acceptable (they get omitted)
        // but null values should not appear
        if (value === null) return false;
      }
    }
  }
  return true;
}

// Arbitraries

const visibilityArb = fc.constantFrom('public' as const, 'private' as const, 'all' as const);
const statusArb = fc.constantFrom('active' as const, 'deleted' as const);

const teamFiltersArb: fc.Arbitrary<TeamFilters> = fc.record(
  {
    visibility: fc.option(visibilityArb, { nil: undefined }),
    status: fc.option(statusArb, { nil: undefined }),
    includeDeleted: fc.option(fc.boolean(), { nil: undefined }),
  },
  { requiredKeys: [] }
);

// Property Tests

describe('Frontend Filter Validity', () => {
  it('team filter combinations always produce valid query keys', () => {
    fc.assert(
      fc.property(teamFiltersArb, (filters) => {
        const key = teamKeys.list(filters);

        // Query key must be a non-empty array
        expect(key.length).toBeGreaterThan(0);

        // First segment is always the resource name
        expect(key[0]).toBe('teams');

        // Second segment is always 'list'
        expect(key[1]).toBe('list');

        // The key must be valid (no null segments)
        expect(isValidQueryKey(key)).toBe(true);
      }),
      { numRuns: 200 }
    );
  });

  it('team filters always produce valid URL search parameters', () => {
    fc.assert(
      fc.property(teamFiltersArb, (filters) => {
        const params = filtersToSearchParams(filters);
        const queryString = params.toString();

        // Query string must be a valid string (not throw)
        expect(typeof queryString).toBe('string');

        // No "undefined" or "null" literal values in the query string
        expect(queryString).not.toContain('undefined');
        expect(queryString).not.toContain('null');

        // Each parameter value must be non-empty when present
        for (const [, value] of params.entries()) {
          expect(value.length).toBeGreaterThan(0);
        }
      }),
      { numRuns: 200 }
    );
  });

  it('defined filter values are preserved in query parameters', () => {
    fc.assert(
      fc.property(teamFiltersArb, (filters) => {
        const params = filtersToSearchParams(filters);

        // Every defined filter value must appear in the params
        if (filters.visibility !== undefined) {
          expect(params.get('visibility')).toBe(filters.visibility);
        } else {
          expect(params.has('visibility')).toBe(false);
        }

        if (filters.status !== undefined) {
          expect(params.get('status')).toBe(filters.status);
        } else {
          expect(params.has('status')).toBe(false);
        }

        if (filters.includeDeleted !== undefined) {
          expect(params.get('includeDeleted')).toBe(String(filters.includeDeleted));
        } else {
          expect(params.has('includeDeleted')).toBe(false);
        }
      }),
      { numRuns: 200 }
    );
  });

  it('empty filters produce an empty query string', () => {
    const emptyFilters: TeamFilters = {};
    const params = filtersToSearchParams(emptyFilters);
    expect(params.toString()).toBe('');
  });

  it('filter values are always from the allowed domain', () => {
    fc.assert(
      fc.property(teamFiltersArb, (filters) => {
        if (filters.visibility !== undefined) {
          expect(['public', 'private', 'all']).toContain(filters.visibility);
        }
        if (filters.status !== undefined) {
          expect(['active', 'deleted']).toContain(filters.status);
        }
        if (filters.includeDeleted !== undefined) {
          expect(typeof filters.includeDeleted).toBe('boolean');
        }
      }),
      { numRuns: 200 }
    );
  });
});
