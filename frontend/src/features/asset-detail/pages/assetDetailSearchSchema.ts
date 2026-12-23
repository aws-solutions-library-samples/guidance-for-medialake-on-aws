import { z } from 'zod';
import { parseRangeParts } from '@/shared/player/searchMatchBar';
import { parseExtentParam } from '@/shared/types/ref';
import { LEFT_PANEL_TAB_IDS, RIGHT_PANEL_TAB_IDS } from '@/features/asset-detail/constants';

/** The `/assets/$assetId` URL state, read by Console's route and by Library. */
export const assetDetailSearchSchema = z.object({
  source: z.enum(['search', 'collection', 'workflow', 'direct']).optional(),
  sourceId: z.string().optional(),
  sourceName: z.string().optional(),
  assetIds: z
    .union([z.string(), z.array(z.string())])
    .transform((value) => (typeof value === 'string' ? value.split(',') : value))
    .optional(),
  currentIndex: z.coerce.number().optional(),
  leftTab: z.enum(LEFT_PANEL_TAB_IDS).optional().catch(undefined),
  rightTab: z.enum(RIGHT_PANEL_TAB_IDS).optional().catch(undefined),
  /**
   * Deep link into the Files deck: `?rep=…&comp=…&v=…`.
   *
   * Sharing "look at this proxy" is the point — a link that only opens the asset
   * leaves the recipient hunting through every representation for the one the
   * sender meant. Mirrors the step deep link on the executions/canvas routes
   * (`?executionId=&step=&tab=`), including its tolerance: a target that no
   * longer resolves falls through to the normal view rather than erroring.
   */
  rep: z.string().optional(),
  comp: z.string().optional(),
  v: z.string().optional(),
  /**
   * Start playback at this offset, in SECONDS: `?t=42.5`.
   *
   * What makes a moment search result useful. A blended search returns timed
   * moments — a transcript line, a shot — and opening the asset at the top left
   * the user to find the moment again by hand, which is most of the value of
   * having searched for it. Seconds rather than milliseconds because that is what
   * the player's seek takes and what every other media URL on the web uses, so a
   * hand-edited link behaves the way someone expects.
   *
   * Tolerant like the Files deck deep link above: an offset past the end of the
   * media is clamped by the player rather than erroring, and an absent one simply
   * opens at the start.
   */
  t: z.coerce.number().min(0).optional(),
  /**
   * The matched moment's OUT point, in seconds: `?t=12.5&te=18.25`.
   *
   * Companion to `t`, and only meaningful with it. `t` says where to open; this says how
   * far the match extends, so the player can mark the span rather than just jumping into
   * the middle of it. A user who lands mid-passage with no highlight cannot tell how much
   * of what they are hearing is the thing they searched for.
   *
   * A semantic moment can be several abutting clips merged into one continuous passage,
   * which is why the span is carried rather than derived from a fixed clip width — the
   * width is an encoder detail and the merged length is the answer.
   *
   * Ignored unless it is greater than `t`: a span ending before the seek point would draw
   * a highlight the playhead has already passed, which reads as a bug rather than as
   * missing data.
   */
  te: z.coerce.number().min(0).optional(),
  /**
   * Where the linked range begins when the player opens later than that, in seconds: an
   * interview link opens at the guest's first turn (`t`) while its bar still covers the
   * lead-in from `ts`. Used only when `ts <= t` and `te > ts`.
   */
  ts: z.coerce.number().min(0).optional(),
  /**
   * The guest's first turn, in seconds, drawn as a "guest joins" mark on the range bar.
   * Used only inside the range (`ts`, or `t`, up to `te`).
   */
  gj: z.coerce.number().min(0).optional(),
  /**
   * The parts of a joined interview, `start-end` pairs in seconds, comma separated:
   * `?t=162.58&te=900&parts=162.58-400,520-900`. The player marks each part in its
   * scrubber (the ad breaks are the gaps between them), and the bar is labelled as an
   * interview. Dropped when it holds no usable part.
   */
  parts: z
    .string()
    .max(512)
    .optional()
    .transform((text) => (text && parseRangeParts(text) ? text : undefined)),
  /**
   * The asset segment this link names, as `serializeExtentParam` spells it
   * (`seg=t:12.5-18.25`, `seg=p:8`, `seg=g:3-4`, `seg=r:x,y,w,h@8`).
   *
   * Identity, separate from where to SEEK: a merged search moment opens at its best
   * match (`t`) while `seg` is the whole extent, and the Segment Metadata tab selects the
   * rows overlapping it. Malformed text is treated as absent rather than failing the
   * navigation, like `t`.
   */
  seg: z
    .string()
    .optional()
    .transform((text) => (text && parseExtentParam(text) ? text : undefined)),
  /**
   * A lane to show for this link, by namespace. A HINT: the lane's production bar is
   * mounted over the budget and over a hidden 👁 state (without changing the saved
   * preference), and the tab opens on it. A lane the asset lacks mounts nothing.
   */
  lane: z.string().min(1).max(128).optional(),
});
