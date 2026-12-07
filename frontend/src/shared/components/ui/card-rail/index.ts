/**
 * `card-rail` — a horizontally scrolling, auto-rotating, looping row of cards.
 *
 * `CardRail` is the component; `cardRailModel` is its geometry, exported because
 * the constants are part of the contract (a caller choosing an interval should be
 * able to start from the default) and because the pure functions are what the
 * scroll behaviour is tested through.
 */

export { CardRail } from './CardRail';
export type { CardRailProps } from './CardRail';
export {
  DEFAULT_AUTO_ADVANCE_MS,
  RAIL_PAGE_FRACTION,
  RAIL_SETTLE_MS,
  buildLoopedItems,
  edgeState,
  isClone,
  loopCorrection,
  pageDelta,
  shouldLoop,
} from './cardRailModel';
export type { LoopGeometry, RailSlot } from './cardRailModel';
