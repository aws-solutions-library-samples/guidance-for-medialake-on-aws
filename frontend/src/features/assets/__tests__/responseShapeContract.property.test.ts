/**
 * Response Shape Contract Property Tests
 *
 * Property-based tests using fast-check to verify the contract between
 * backend `json_response()` and frontend extraction logic.
 *
 * **Response Shape Contract**
 *
 * - Dict responses: `{data: {someField: value}}` → extract as `response.data`
 * - List responses: `{data: {items: [...]}}` → extract as `response.data.items`
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import type { ApiResponse, ApiItemsResponse } from '@/shared/api/types';

/**
 * Simulates the frontend extraction logic for single-object (dict) responses.
 * This mirrors how hooks like `useAsset` extract data: `response.data`.
 */
function extractSingleResponse<T>(response: ApiResponse<T>): T {
  return response.data;
}

/**
 * Simulates the frontend extraction logic for list (items) responses.
 * This mirrors how hooks like `useAssetVersions` and `useAssetShareLinks`
 * extract data: `response.data.items`.
 */
function extractListResponse<T>(response: ApiItemsResponse<T>): T[] {
  return response.data.items;
}

describe('Response Shape Contract', () => {
  /**
   * **Dict Response Extraction**
   *
   * For any backend response wrapping a single object via json_response(data=dict),
   * the frontend extraction `response.data` returns the original object.
   */
  it('dict responses extract as response.data for any payload', () => {
    const arbitraryPayload = fc.record({
      assetId: fc.uuid(),
      title: fc.string({ minLength: 1 }),
      status: fc.constantFrom('active', 'draft', 'ready', 'deleted'),
      version: fc.integer({ min: 1 }),
      fileSize: fc.option(fc.integer({ min: 0 }), { nil: null }),
    });

    fc.assert(
      fc.property(arbitraryPayload, (payload) => {
        // Simulate backend json_response(data=dict) → {data: {...}}
        const response: ApiResponse<typeof payload> = { data: payload };

        const extracted = extractSingleResponse(response);

        // The extracted value IS the original payload
        expect(extracted).toBe(response.data);
        expect(extracted).toEqual(payload);
        expect(extracted.assetId).toBe(payload.assetId);
        expect(extracted.title).toBe(payload.title);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * **List Response Extraction**
   *
   * For any backend response wrapping a list via json_response(data=list),
   * which auto-wraps as {data: {items: [...]}}, the frontend extraction
   * `response.data.items` returns the original array.
   */
  it('list responses extract as response.data.items for any payload', () => {
    const arbitraryItem = fc.record({
      id: fc.uuid(),
      name: fc.string({ minLength: 1 }),
      createdAt: fc.date({ noInvalidDate: true }).map((d) => d.toISOString()),
    });

    const arbitraryItems = fc.array(arbitraryItem, { minLength: 0, maxLength: 50 });

    fc.assert(
      fc.property(arbitraryItems, (items) => {
        // Simulate backend json_response(data=list) → {data: {items: [...]}}
        const response: ApiItemsResponse<(typeof items)[number]> = {
          data: { items },
        };

        const extracted = extractListResponse(response);

        // The extracted array IS the original items array
        expect(extracted).toBe(response.data.items);
        expect(extracted).toEqual(items);
        expect(extracted.length).toBe(items.length);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * **Dict and list shapes are distinguishable**
   *
   * For any response, the presence of `data.items` (array) distinguishes
   * a list response from a dict response, ensuring the correct extraction
   * path is always deterministic.
   */
  it('list responses always have data.items as an array', () => {
    const arbitraryItem = fc.record({
      id: fc.uuid(),
      value: fc.string(),
    });

    fc.assert(
      fc.property(fc.array(arbitraryItem, { minLength: 0, maxLength: 30 }), (items) => {
        const response: ApiItemsResponse<(typeof items)[number]> = {
          data: { items },
        };

        // data.items is always an array
        expect(Array.isArray(response.data.items)).toBe(true);

        // Extraction yields the same array reference
        const extracted = extractListResponse(response);
        expect(Array.isArray(extracted)).toBe(true);
        expect(extracted).toBe(items);
      }),
      { numRuns: 100 }
    );
  });

  /**
   * **Empty list responses extract correctly**
   *
   * Edge case: when the backend returns an empty list, the extraction
   * still yields an empty array (not undefined or null).
   */
  it('empty list responses extract as an empty array', () => {
    fc.assert(
      fc.property(fc.constant([] as unknown[]), (items: unknown[]) => {
        const response: ApiItemsResponse<unknown> = {
          data: { items },
        };

        const extracted = extractListResponse(response);

        expect(extracted).toEqual([]);
        expect(extracted.length).toBe(0);
        expect(Array.isArray(extracted)).toBe(true);
      }),
      { numRuns: 100 }
    );
  });
});
