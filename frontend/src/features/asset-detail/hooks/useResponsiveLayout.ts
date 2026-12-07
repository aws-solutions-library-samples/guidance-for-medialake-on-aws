/**
 * useResponsiveLayout Hook
 *
 * Handles responsive breakpoint detection for the asset detail page.
 * Uses window.matchMedia for efficient viewport width detection.
 *
 * Breakpoints:
 * - wide desktop (≥1536px): Full three-column layout with both panels visible
 * - xl/lg (1024-1535px): Single-panel layout with a compact header
 * - md (<1024px): Single panel visible with toggle to switch between left and right
 * - sm (<768px): Back arrow + asset name only, actions in overflow menu
 *
 * @requirements 18.1, 18.2, 18.3, 18.4
 */

import { useState, useEffect, useCallback } from 'react';

export type BreakpointSize = 'sm' | 'md' | 'lg' | 'xl';

export interface ResponsiveLayoutState {
  /** Current breakpoint size */
  breakpoint: BreakpointSize;
  /** Viewport width in pixels */
  width: number;
  /** Whether both panels should be visible */
  showBothPanels: boolean;
  /** Whether the selected panel sits beside the media stage on desktop widths. */
  inlineSinglePanel: boolean;
  /** Whether the selected panel is full-width below the media stage (800-1023px). */
  tabletStacked: boolean;
  /** Whether to use compact header (icon-only buttons) */
  compactHeader: boolean;
  /** Whether to use minimal header (back + name only) */
  minimalHeader: boolean;
  /** Whether to show full breadcrumb or truncated */
  truncateBreadcrumb: boolean;
  /** Whether actions should be in overflow menu */
  actionsInOverflow: boolean;
  /** Which panel is currently active (for single-panel mode) */
  activePanel: 'left' | 'right';
}

export interface UseResponsiveLayoutOptions {
  /** Initial active panel for single-panel mode */
  initialActivePanel?: 'left' | 'right';
}

export interface UseResponsiveLayoutReturn extends ResponsiveLayoutState {
  /** Toggle between left and right panel in single-panel mode */
  toggleActivePanel: () => void;
  /** Set the active panel directly */
  setActivePanel: (panel: 'left' | 'right') => void;
  /** Check if current breakpoint is at least the given size */
  isAtLeast: (size: BreakpointSize) => boolean;
  /** Check if current breakpoint is at most the given size */
  isAtMost: (size: BreakpointSize) => boolean;
}

// Breakpoint values in pixels
const BREAKPOINTS = {
  sm: 640,
  md: 768,
  lg: 1024,
  xl: 1280,
} as const;

/** Supported tablet range gets a full-width inspector below the media stage. */
const TABLET_STACKED_MIN_WIDTH = 800;

/** Minimum width that can preserve two useful rails and the media stage. */
const DUAL_PANEL_MIN_WIDTH = 1536;

// Breakpoint order for comparison
const BREAKPOINT_ORDER: BreakpointSize[] = ['sm', 'md', 'lg', 'xl'];

/**
 * Get the current breakpoint based on viewport width
 */
function getBreakpoint(width: number): BreakpointSize {
  if (width >= BREAKPOINTS.xl) return 'xl';
  if (width >= BREAKPOINTS.lg) return 'lg';
  if (width >= BREAKPOINTS.md) return 'md';
  return 'sm';
}

/**
 * Get the current viewport width
 */
function getViewportWidth(): number {
  if (typeof window === 'undefined') return BREAKPOINTS.xl; // SSR fallback
  return window.innerWidth;
}

/**
 * Hook for responsive layout management
 */
export function useResponsiveLayout({
  initialActivePanel = 'right',
}: UseResponsiveLayoutOptions = {}): UseResponsiveLayoutReturn {
  const [width, setWidth] = useState(getViewportWidth);
  const [activePanel, setActivePanel] = useState<'left' | 'right'>(initialActivePanel);

  // Update width on resize
  useEffect(() => {
    const handleResize = () => {
      setWidth(window.innerWidth);
    };

    // Use matchMedia for more efficient resize handling
    const mediaQueries = Object.entries(BREAKPOINTS).map(([, value]) => {
      const mq = window.matchMedia(`(min-width: ${value}px)`);
      mq.addEventListener('change', handleResize);
      return mq;
    });

    // Also listen to resize for width updates
    window.addEventListener('resize', handleResize);

    return () => {
      mediaQueries.forEach((mq) => {
        mq.removeEventListener('change', handleResize);
      });
      window.removeEventListener('resize', handleResize);
    };
  }, []);

  const breakpoint = getBreakpoint(width);

  // Derived state based on breakpoint
  // Dual rails need room for both panel minima, gutters, title, and a useful player.
  // At 1440px the old 320 + 320 rails squeezed the stage to roughly 662px.
  const showBothPanels = width >= DUAL_PANEL_MIN_WIDTH;
  const inlineSinglePanel = !showBothPanels && width >= BREAKPOINTS.lg;
  const tabletStacked = width >= TABLET_STACKED_MIN_WIDTH && width < BREAKPOINTS.lg;
  const compactHeader = width >= BREAKPOINTS.md && width < DUAL_PANEL_MIN_WIDTH;
  const minimalHeader = breakpoint === 'sm';
  const truncateBreadcrumb = width < DUAL_PANEL_MIN_WIDTH;
  const actionsInOverflow = breakpoint === 'sm';

  const toggleActivePanel = useCallback(() => {
    setActivePanel((prev) => (prev === 'left' ? 'right' : 'left'));
  }, []);

  const isAtLeast = useCallback(
    (size: BreakpointSize): boolean => {
      const currentIndex = BREAKPOINT_ORDER.indexOf(breakpoint);
      const targetIndex = BREAKPOINT_ORDER.indexOf(size);
      return currentIndex >= targetIndex;
    },
    [breakpoint]
  );

  const isAtMost = useCallback(
    (size: BreakpointSize): boolean => {
      const currentIndex = BREAKPOINT_ORDER.indexOf(breakpoint);
      const targetIndex = BREAKPOINT_ORDER.indexOf(size);
      return currentIndex <= targetIndex;
    },
    [breakpoint]
  );

  return {
    breakpoint,
    width,
    showBothPanels,
    inlineSinglePanel,
    tabletStacked,
    compactHeader,
    minimalHeader,
    truncateBreadcrumb,
    actionsInOverflow,
    activePanel,
    toggleActivePanel,
    setActivePanel,
    isAtLeast,
    isAtMost,
  };
}

/**
 * Export breakpoint constants for use in tests and other components
 */
export { BREAKPOINTS, BREAKPOINT_ORDER, DUAL_PANEL_MIN_WIDTH, TABLET_STACKED_MIN_WIDTH };
