/**
 * The page-level brush handler, provided once and picked up by every MetricPanel.
 *
 * A service page draws dozens of charts across three tabs, nested inside panels
 * that have no other reason to know about zooming. A context lets each chart brush
 * the page's span without threading a callback through every intermediate
 * component; a chart outside a provider simply does not brush.
 */

import { createContext, useContext } from 'react';

export type BrushHandler = (start: Date, end: Date) => void;

export const TimeBrushContext = createContext<BrushHandler | undefined>(undefined);

export function usePageBrush(): BrushHandler | undefined {
  return useContext(TimeBrushContext);
}
