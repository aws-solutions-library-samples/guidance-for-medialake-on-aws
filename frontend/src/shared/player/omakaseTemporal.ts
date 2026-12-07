/**
 * Runtime values for Omakase's `TimedItemTemporalType` string enum.
 *
 * Why not import the enum: it is a VALUE export of `@byomakase/omakase-player`,
 * a ~4 MB bundle that also pulls in hls.js. The pure marker-projection helpers
 * that need these two strings are statically imported by app-shell-reachable
 * code, so a value import made the whole player a static dependency — Rollup
 * then hoisted `import "./vendor-omakase-*.js"` into the entry chunk and every
 * route, downloading and evaluating the player on every page load. The player
 * itself is (and must stay) loaded lazily by `useOmakasePlayer`.
 *
 * The `import type` is erased at runtime; the assertions are checked against
 * the installed definitions, so a renamed/removed member fails typecheck.
 */

import type { TimedItemTemporalType } from '@byomakase/omakase-player';

export const TEMPORAL_MOMENT = 'MOMENT' as TimedItemTemporalType.MOMENT;
export const TEMPORAL_SPAN = 'SPAN' as TimedItemTemporalType.SPAN;
