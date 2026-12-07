/**
 * Panel Property Tests
 *
 * Property-based tests for panel collapse/expand state restoration.
 *
 * Panel Collapse/Expand State Restoration
 */

import { describe, it, expect, beforeEach } from 'vitest';
import * as fc from 'fast-check';
import { act, renderHook } from '@testing-library/react';

// We need to test the store behavior for panel state restoration
// Import the store hooks
import {
  useLeftPanelOpen,
  useLeftPanelWidth,
  useRightPanelOpen,
  useRightPanelWidth,
  useAssetDetailActions,
  PANEL_MIN_WIDTH,
  PANEL_MAX_WIDTH,
} from '../../store/assetDetailStore';

describe('Panel Property Tests', () => {
  /**
   * Panel Collapse/Expand State Restoration
   *
   * For any panel that is collapsed and then expanded, the panel width
   * SHALL return to its previous width before collapse.
   */
  describe('Panel Collapse/Expand State Restoration', () => {
    beforeEach(() => {
      // Clear localStorage before each test
      localStorage.clear();
    });

    it('should preserve left panel width after collapse and expand cycle', () => {
      fc.assert(
        fc.property(fc.integer({ min: PANEL_MIN_WIDTH, max: PANEL_MAX_WIDTH }), (initialWidth) => {
          // Render hooks
          const { result: openResult } = renderHook(() => useLeftPanelOpen());
          const { result: widthResult } = renderHook(() => useLeftPanelWidth());
          const { result: actionsResult } = renderHook(() => useAssetDetailActions());

          // Set initial width
          act(() => {
            actionsResult.current.setLeftPanelWidth(initialWidth);
          });

          // Verify initial width is set
          expect(widthResult.current).toBe(initialWidth);

          // Collapse the panel
          act(() => {
            actionsResult.current.setLeftPanelOpen(false);
          });

          expect(openResult.current).toBe(false);

          // Expand the panel
          act(() => {
            actionsResult.current.setLeftPanelOpen(true);
          });

          expect(openResult.current).toBe(true);

          // Width should be preserved after collapse/expand cycle
          expect(widthResult.current).toBe(initialWidth);
        }),
        { numRuns: 100 }
      );
    });

    it('should preserve right panel width after collapse and expand cycle', () => {
      fc.assert(
        fc.property(fc.integer({ min: PANEL_MIN_WIDTH, max: PANEL_MAX_WIDTH }), (initialWidth) => {
          // Render hooks
          const { result: openResult } = renderHook(() => useRightPanelOpen());
          const { result: widthResult } = renderHook(() => useRightPanelWidth());
          const { result: actionsResult } = renderHook(() => useAssetDetailActions());

          // Set initial width
          act(() => {
            actionsResult.current.setRightPanelWidth(initialWidth);
          });

          // Verify initial width is set
          expect(widthResult.current).toBe(initialWidth);

          // Collapse the panel
          act(() => {
            actionsResult.current.setRightPanelOpen(false);
          });

          expect(openResult.current).toBe(false);

          // Expand the panel
          act(() => {
            actionsResult.current.setRightPanelOpen(true);
          });

          expect(openResult.current).toBe(true);

          // Width should be preserved after collapse/expand cycle
          expect(widthResult.current).toBe(initialWidth);
        }),
        { numRuns: 100 }
      );
    });

    it('should preserve width through multiple toggle cycles', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: PANEL_MIN_WIDTH, max: PANEL_MAX_WIDTH }),
          fc.integer({ min: 1, max: 5 }),
          (initialWidth, toggleCount) => {
            const { result: widthResult } = renderHook(() => useLeftPanelWidth());
            const { result: actionsResult } = renderHook(() => useAssetDetailActions());

            // Set initial width
            act(() => {
              actionsResult.current.setLeftPanelWidth(initialWidth);
            });

            // Toggle multiple times
            for (let i = 0; i < toggleCount; i++) {
              act(() => {
                actionsResult.current.toggleLeftPanel();
              });
            }

            // Width should always be preserved regardless of toggle count
            expect(widthResult.current).toBe(initialWidth);
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should animate to collapsed state (width becomes 0 visually but state preserved)', () => {
      // This test verifies the conceptual behavior:
      // When collapsed, the visual width is 0, but the stored width is preserved
      fc.assert(
        fc.property(fc.integer({ min: PANEL_MIN_WIDTH, max: PANEL_MAX_WIDTH }), (storedWidth) => {
          const { result: openResult } = renderHook(() => useLeftPanelOpen());
          const { result: widthResult } = renderHook(() => useLeftPanelWidth());
          const { result: actionsResult } = renderHook(() => useAssetDetailActions());

          // Set width and collapse
          act(() => {
            actionsResult.current.setLeftPanelWidth(storedWidth);
            actionsResult.current.setLeftPanelOpen(false);
          });

          // Panel is collapsed
          expect(openResult.current).toBe(false);

          // But stored width is preserved
          expect(widthResult.current).toBe(storedWidth);

          // When expanded, width is immediately available
          act(() => {
            actionsResult.current.setLeftPanelOpen(true);
          });

          expect(widthResult.current).toBe(storedWidth);
        }),
        { numRuns: 100 }
      );
    });
  });
});
