/**
 * Fit options for the authoring canvas: fit inside the part of the canvas the user sees.
 *
 * The canvas runs under the navigation rail and its open lane on the left, the floating
 * header above and the minimap and controls below. A plain `fitView` centred the graph on
 * the whole container and put the first node under the Library lane (UI review,
 * Same insets as the execution replay canvas.
 */
import { useMemo } from 'react';
import type { FitViewOptions } from '@xyflow/react';
import { useLeftMenuSidebarWidth } from '@/features/layout';

export function useCanvasFitOptions(): FitViewOptions {
  const sidebarWidth = useLeftMenuSidebarWidth();
  return useMemo<FitViewOptions>(
    () => ({
      padding: {
        left: `${sidebarWidth + 32}px`,
        top: '144px',
        right: '96px',
        bottom: '48px',
      },
    }),
    [sidebarWidth]
  );
}
