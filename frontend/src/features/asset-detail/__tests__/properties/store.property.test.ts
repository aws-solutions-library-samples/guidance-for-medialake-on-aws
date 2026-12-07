/**
 * Property-Based Tests for Asset Detail Store
 *
 * Panel Width Constraints
 *
 * View History Management
 *
 * Navigation Context Sequential Navigation
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { renderHook, act } from '@testing-library/react';
import {
  useLeftPanelWidth,
  useRightPanelWidth,
  useViewHistory,
  useNavigationContext,
  useAssetDetailActions,
  PANEL_MIN_WIDTH,
  PANEL_MAX_WIDTH,
} from '../../store/assetDetailStore';
import type { AssetType } from '../../types';

describe('Asset Detail Store - Property Tests', () => {
  beforeEach(() => {
    // Clear localStorage before each test
    localStorage.clear();
  });

  describe('Panel Width Constraints', () => {
    /**
     * Panel Width Constraints
     * *For any* resize operation on a metadata panel, the resulting width SHALL be
     * clamped between the minimum (280px) and maximum (500px) constraints.
     */
    it('should clamp left panel width between min and max', () => {
      fc.assert(
        fc.property(fc.integer({ min: -1000, max: 2000 }), (width) => {
          const { result } = renderHook(() => ({
            width: useLeftPanelWidth(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.setLeftPanelWidth(width);
          });

          const resultWidth = result.current.width;
          expect(resultWidth).toBeGreaterThanOrEqual(PANEL_MIN_WIDTH);
          expect(resultWidth).toBeLessThanOrEqual(PANEL_MAX_WIDTH);
        }),
        { numRuns: 100 }
      );
    });

    it('should clamp right panel width between min and max', () => {
      fc.assert(
        fc.property(fc.integer({ min: -1000, max: 2000 }), (width) => {
          const { result } = renderHook(() => ({
            width: useRightPanelWidth(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.setRightPanelWidth(width);
          });

          const resultWidth = result.current.width;
          expect(resultWidth).toBeGreaterThanOrEqual(PANEL_MIN_WIDTH);
          expect(resultWidth).toBeLessThanOrEqual(PANEL_MAX_WIDTH);
        }),
        { numRuns: 100 }
      );
    });

    it('should preserve valid widths within constraints', () => {
      fc.assert(
        fc.property(fc.integer({ min: PANEL_MIN_WIDTH, max: PANEL_MAX_WIDTH }), (width) => {
          const { result } = renderHook(() => ({
            width: useLeftPanelWidth(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.setLeftPanelWidth(width);
          });

          expect(result.current.width).toBe(width);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('View History Management', () => {
    /**
     * View History Management
     * *For any* asset viewed, the view history SHALL contain that asset with the
     * most recent view appearing first, and the history SHALL not exceed the
     * maximum size (10 items).
     */
    const assetTypeArb = fc.constantFrom<AssetType>(
      'video',
      'audio',
      'image',
      '3d',
      'pdf',
      'document'
    );

    const viewHistoryItemArb = fc.record({
      assetId: fc.uuid(),
      assetName: fc.string({ minLength: 1, maxLength: 50 }),
      thumbnail: fc.option(fc.webUrl(), { nil: undefined }),
      assetType: assetTypeArb,
    });

    it('should add new items to the beginning of history', () => {
      fc.assert(
        fc.property(viewHistoryItemArb, (item) => {
          const { result } = renderHook(() => ({
            history: useViewHistory(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.clearHistory();
            result.current.actions.addToHistory(item);
          });

          const history = result.current.history;
          expect(history.length).toBeGreaterThan(0);
          expect(history[0].assetId).toBe(item.assetId);
          expect(history[0].assetName).toBe(item.assetName);
        }),
        { numRuns: 100 }
      );
    });

    it('should not exceed maximum history size', () => {
      fc.assert(
        fc.property(fc.array(viewHistoryItemArb, { minLength: 15, maxLength: 20 }), (items) => {
          const { result } = renderHook(() => ({
            history: useViewHistory(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.clearHistory();
            items.forEach((item) => {
              result.current.actions.addToHistory(item);
            });
          });

          expect(result.current.history.length).toBeLessThanOrEqual(10);
        }),
        { numRuns: 100 }
      );
    });

    it('should remove duplicate entries when adding same asset', () => {
      fc.assert(
        fc.property(viewHistoryItemArb, (item) => {
          const { result } = renderHook(() => ({
            history: useViewHistory(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.clearHistory();
            // Add same item twice
            result.current.actions.addToHistory(item);
            result.current.actions.addToHistory(item);
          });

          const history = result.current.history;
          const duplicates = history.filter((h) => h.assetId === item.assetId);
          expect(duplicates.length).toBe(1);
        }),
        { numRuns: 100 }
      );
    });

    it('should include viewedAt timestamp as ISO string', () => {
      fc.assert(
        fc.property(viewHistoryItemArb, (item) => {
          const beforeAdd = new Date().toISOString();

          const { result } = renderHook(() => ({
            history: useViewHistory(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.clearHistory();
            result.current.actions.addToHistory(item);
          });

          const afterAdd = new Date().toISOString();
          const history = result.current.history;

          expect(typeof history[0].viewedAt).toBe('string');
          expect(history[0].viewedAt >= beforeAdd).toBe(true);
          expect(history[0].viewedAt <= afterAdd).toBe(true);
        }),
        { numRuns: 100 }
      );
    });
  });

  describe('Navigation Context Sequential Navigation', () => {
    /**
     * Navigation Context Sequential Navigation
     * *For any* navigation context with an asset list, navigating to previous/next
     * SHALL return the correct adjacent asset ID, or null if at the boundary.
     */
    const navigationContextArb = fc.record({
      source: fc.constantFrom('search', 'collection', 'workflow', 'direct'),
      sourceId: fc.option(fc.uuid(), { nil: undefined }),
      sourceName: fc.option(fc.string({ minLength: 1, maxLength: 30 }), {
        nil: undefined,
      }),
      assetIds: fc.array(fc.uuid(), { minLength: 1, maxLength: 20 }),
      currentIndex: fc.nat(),
    });

    it('should return correct previous asset ID', () => {
      fc.assert(
        fc.property(navigationContextArb, (context) => {
          // Ensure currentIndex is valid
          const validIndex = Math.min(context.currentIndex, context.assetIds.length - 1);
          const validContext = { ...context, currentIndex: validIndex };

          const { result } = renderHook(() => ({
            context: useNavigationContext(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.setNavigationContext(validContext);
          });

          const prevId = result.current.actions.navigateToPrevious();

          if (validIndex === 0) {
            expect(prevId).toBeNull();
          } else {
            expect(prevId).toBe(validContext.assetIds[validIndex - 1]);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('should return correct next asset ID', () => {
      fc.assert(
        fc.property(navigationContextArb, (context) => {
          // Ensure currentIndex is valid
          const validIndex = Math.min(context.currentIndex, context.assetIds.length - 1);
          const validContext = { ...context, currentIndex: validIndex };

          const { result } = renderHook(() => ({
            context: useNavigationContext(),
            actions: useAssetDetailActions(),
          }));

          act(() => {
            result.current.actions.setNavigationContext(validContext);
          });

          const nextId = result.current.actions.navigateToNext();

          if (validIndex >= validContext.assetIds.length - 1) {
            expect(nextId).toBeNull();
          } else {
            expect(nextId).toBe(validContext.assetIds[validIndex + 1]);
          }
        }),
        { numRuns: 100 }
      );
    });

    it('should return null when no navigation context', () => {
      const { result } = renderHook(() => ({
        actions: useAssetDetailActions(),
      }));

      act(() => {
        result.current.actions.setNavigationContext(null);
      });

      expect(result.current.actions.navigateToPrevious()).toBeNull();
      expect(result.current.actions.navigateToNext()).toBeNull();
    });

    it('should return null when assetIds is empty', () => {
      const { result } = renderHook(() => ({
        actions: useAssetDetailActions(),
      }));

      act(() => {
        result.current.actions.setNavigationContext({
          source: 'search',
          assetIds: [],
          currentIndex: 0,
        });
      });

      expect(result.current.actions.navigateToPrevious()).toBeNull();
      expect(result.current.actions.navigateToNext()).toBeNull();
    });
  });
});
