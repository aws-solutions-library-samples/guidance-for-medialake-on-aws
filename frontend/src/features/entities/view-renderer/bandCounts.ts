/**
 * The band count a section's own count line would only repeat.
 *
 * A drawn group band shows the sum of its members' primary counts ("APPEARANCES 5"). When
 * exactly one member of that band is counted, the band's number IS that member's number,
 * and the card's own line under its title ("5 items") says the same thing a second time.
 * `ContentRegion` publishes `sectionId → band count` for those sole counted members; the
 * count line compares it with the number it is about to draw and stays off the page only
 * when the two agree. A card whose number differs (an asset card under a chip) keeps its line, because then the
 * line is information and not an echo.
 *
 * The band and a relationship card read ONE number: the summary count capped at what this
 * session's unlinks left (`capLinkCount`, applied once in `useContextSummary`), so they agree
 * after a removal and the echo stays hidden. The one remaining difference is an asset card under
 * a filter chip: it shows the chip's count where the band counts everything the section can
 * reach, so that line stays and names the chip's kind ("6 videos"). Two cards in one band sum.
 *
 * Outside a provider (a test, the builder's preview before a band exists) the map is empty
 * and every count line is drawn.
 */

import { createContext, useContext } from 'react';

const NONE: ReadonlyMap<string, number> = new Map<string, number>();

export const BandCountContext = createContext<ReadonlyMap<string, number>>(NONE);

/** Whether `sectionId`'s count line would repeat the band's number `count`. */
export function useCountRepeatsBand(sectionId: string, count: number | null): boolean {
  const echoed = useContext(BandCountContext).get(sectionId);
  return count !== null && echoed === count;
}
