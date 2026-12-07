/**
 * Responsive Layout Property Tests
 *
 * Responsive Layout Breakpoints
 *
 * _For any_ viewport width, the layout SHALL display the correct number of panels:
 * both panels for ≥1280px, one panel with toggle for <1024px.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import * as fc from 'fast-check';
import {
  useResponsiveLayout,
  BREAKPOINTS,
  BREAKPOINT_ORDER,
  DUAL_PANEL_MIN_WIDTH,
  TABLET_STACKED_MIN_WIDTH,
  type BreakpointSize,
} from '../../hooks/useResponsiveLayout';

// Mock window.matchMedia
const mockMatchMedia = vi.fn();

describe('Responsive Layout Property Tests', () => {
  let originalInnerWidth: number;
  let originalMatchMedia: typeof window.matchMedia;

  beforeEach(() => {
    originalInnerWidth = window.innerWidth;
    originalMatchMedia = window.matchMedia;

    // Mock matchMedia
    window.matchMedia = mockMatchMedia.mockImplementation((query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
  });

  afterEach(() => {
    Object.defineProperty(window, 'innerWidth', {
      writable: true,
      configurable: true,
      value: originalInnerWidth,
    });
    window.matchMedia = originalMatchMedia;
    vi.clearAllMocks();
  });

  /**
   * Helper to set viewport width
   */
  function setViewportWidth(width: number) {
    Object.defineProperty(window, 'innerWidth', {
      writable: true,
      configurable: true,
      value: width,
    });
  }

  describe('Responsive Layout Breakpoints', () => {
    it('should show both panels only when the viewport can preserve a useful media stage', () => {
      fc.assert(
        fc.property(fc.integer({ min: DUAL_PANEL_MIN_WIDTH, max: 3840 }), (width) => {
          setViewportWidth(width);
          const { result, unmount } = renderHook(() => useResponsiveLayout());

          expect(result.current.breakpoint).toBe('xl');
          expect(result.current.showBothPanels).toBe(true);
          expect(result.current.compactHeader).toBe(false);
          expect(result.current.minimalHeader).toBe(false);

          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('uses single-panel mode from xl through 1440px so the title and player stay useful', () => {
      fc.assert(
        fc.property(fc.integer({ min: BREAKPOINTS.xl, max: DUAL_PANEL_MIN_WIDTH - 1 }), (width) => {
          setViewportWidth(width);
          const { result, unmount } = renderHook(() => useResponsiveLayout());

          expect(result.current.breakpoint).toBe('xl');
          expect(result.current.showBothPanels).toBe(false);
          expect(result.current.compactHeader).toBe(true);
          expect(result.current.truncateBreadcrumb).toBe(true);

          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should use compact header for viewport width 1024-1279px (lg breakpoint)', () => {
      fc.assert(
        fc.property(fc.integer({ min: BREAKPOINTS.lg, max: BREAKPOINTS.xl - 1 }), (width) => {
          setViewportWidth(width);
          const { result, unmount } = renderHook(() => useResponsiveLayout());

          expect(result.current.breakpoint).toBe('lg');
          expect(result.current.showBothPanels).toBe(false);
          expect(result.current.compactHeader).toBe(true);
          expect(result.current.minimalHeader).toBe(false);
          expect(result.current.truncateBreadcrumb).toBe(true);

          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('uses the full-width stacked tablet layout from 800-1023px', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: TABLET_STACKED_MIN_WIDTH, max: BREAKPOINTS.lg - 1 }),
          (width) => {
            setViewportWidth(width);
            const { result, unmount } = renderHook(() => useResponsiveLayout());

            expect(result.current.breakpoint).toBe('md');
            expect(result.current.showBothPanels).toBe(false);
            expect(result.current.inlineSinglePanel).toBe(false);
            expect(result.current.tabletStacked).toBe(true);
            expect(result.current.compactHeader).toBe(true);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('keeps the legacy narrow layout below the supported tablet width', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: BREAKPOINTS.md, max: TABLET_STACKED_MIN_WIDTH - 1 }),
          (width) => {
            setViewportWidth(width);
            const { result, unmount } = renderHook(() => useResponsiveLayout());

            expect(result.current.breakpoint).toBe('md');
            expect(result.current.tabletStacked).toBe(false);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should use minimal header for viewport width < 768px (sm breakpoint)', () => {
      fc.assert(
        fc.property(
          fc.integer({ min: 320, max: BREAKPOINTS.md - 1 }), // 320px to md
          (width) => {
            setViewportWidth(width);
            const { result, unmount } = renderHook(() => useResponsiveLayout());

            expect(result.current.breakpoint).toBe('sm');
            expect(result.current.showBothPanels).toBe(false);
            expect(result.current.minimalHeader).toBe(true);
            expect(result.current.actionsInOverflow).toBe(true);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should toggle active panel correctly in single-panel mode', () => {
      setViewportWidth(900); // md breakpoint
      const { result, unmount } = renderHook(() =>
        useResponsiveLayout({ initialActivePanel: 'left' })
      );

      expect(result.current.activePanel).toBe('left');

      act(() => {
        result.current.toggleActivePanel();
      });

      expect(result.current.activePanel).toBe('right');

      act(() => {
        result.current.toggleActivePanel();
      });

      expect(result.current.activePanel).toBe('left');

      unmount();
    });

    it('should set active panel directly', () => {
      fc.assert(
        fc.property(
          fc.constantFrom<'left' | 'right'>('left', 'right'),
          fc.constantFrom<'left' | 'right'>('left', 'right'),
          (initial, target) => {
            setViewportWidth(900);
            const { result, unmount } = renderHook(() =>
              useResponsiveLayout({ initialActivePanel: initial })
            );

            act(() => {
              result.current.setActivePanel(target);
            });

            expect(result.current.activePanel).toBe(target);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should correctly identify breakpoint comparisons with isAtLeast', () => {
      const breakpointWidths: Record<BreakpointSize, number> = {
        sm: 500,
        md: 800,
        lg: 1100,
        xl: 1400,
      };

      fc.assert(
        fc.property(
          fc.constantFrom<BreakpointSize>(...BREAKPOINT_ORDER),
          fc.constantFrom<BreakpointSize>(...BREAKPOINT_ORDER),
          (currentBreakpoint, targetBreakpoint) => {
            setViewportWidth(breakpointWidths[currentBreakpoint]);
            const { result, unmount } = renderHook(() => useResponsiveLayout());

            const currentIndex = BREAKPOINT_ORDER.indexOf(currentBreakpoint);
            const targetIndex = BREAKPOINT_ORDER.indexOf(targetBreakpoint);
            const expected = currentIndex >= targetIndex;

            expect(result.current.isAtLeast(targetBreakpoint)).toBe(expected);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should correctly identify breakpoint comparisons with isAtMost', () => {
      const breakpointWidths: Record<BreakpointSize, number> = {
        sm: 500,
        md: 800,
        lg: 1100,
        xl: 1400,
      };

      fc.assert(
        fc.property(
          fc.constantFrom<BreakpointSize>(...BREAKPOINT_ORDER),
          fc.constantFrom<BreakpointSize>(...BREAKPOINT_ORDER),
          (currentBreakpoint, targetBreakpoint) => {
            setViewportWidth(breakpointWidths[currentBreakpoint]);
            const { result, unmount } = renderHook(() => useResponsiveLayout());

            const currentIndex = BREAKPOINT_ORDER.indexOf(currentBreakpoint);
            const targetIndex = BREAKPOINT_ORDER.indexOf(targetBreakpoint);
            const expected = currentIndex <= targetIndex;

            expect(result.current.isAtMost(targetBreakpoint)).toBe(expected);

            unmount();
          }
        ),
        { numRuns: 100 }
      );
    });

    it('should truncate breadcrumb for all breakpoints except xl', () => {
      fc.assert(
        fc.property(fc.integer({ min: 320, max: 3840 }), (width) => {
          setViewportWidth(width);
          const { result, unmount } = renderHook(() => useResponsiveLayout());

          expect(result.current.truncateBreadcrumb).toBe(width < DUAL_PANEL_MIN_WIDTH);

          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should report correct viewport width', () => {
      fc.assert(
        fc.property(fc.integer({ min: 320, max: 3840 }), (width) => {
          setViewportWidth(width);
          const { result, unmount } = renderHook(() => useResponsiveLayout());

          expect(result.current.width).toBe(width);

          unmount();
        }),
        { numRuns: 100 }
      );
    });

    it('should default to right panel as initial active panel', () => {
      setViewportWidth(900);
      const { result, unmount } = renderHook(() => useResponsiveLayout());

      expect(result.current.activePanel).toBe('right');

      unmount();
    });
  });
});
