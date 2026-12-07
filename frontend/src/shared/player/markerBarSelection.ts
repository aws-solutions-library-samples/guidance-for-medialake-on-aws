/**
 * Which marker bars to mount, and what colour they are. Pure.
 *
 * The server owns label, group, order and colour token; the client owns how many bars the
 * surface can afford and resolves the token against the active theme.
 *
 * Only bars that will be SEEN are mounted. A hidden bar would hold an empty track — markers
 * are fetched lazily for visible bars only — so creating it early saves nothing and spends
 * one of the ten mount slots on a lane nobody is looking at. `defaultVisible` therefore
 * seeds the client's initial visibility, not the mount decision, and both "not shown" axes
 * (an eye toggle and a candidate opt-in) are treated alike: not mounted.
 */

import { resolveMarkerColor } from '@/config/marker-colors';
import type { MarkerTokenPalette } from '@/config/marker-tokens';
import type { MarkerBar } from '@/features/asset-detail/api/segments';
import type { MarkerBarSpec } from './MarkerBarRegistry';

/**
 * How many bars the player mounts at once.
 *
 * A ceiling on vertical space and on canvas work, not on data: the bars endpoint
 * returns every lane and the Segment Metadata tab shows them all. With
 * `display: 'split'` a chatty asset exceeds this easily, which is why `order` is
 * authoritative — the cut has to be meaningful rather than arbitrary.
 */
export const MARKER_BAR_MOUNT_BUDGET = 10;

export interface MarkerBarSelectionOptions {
  /** Resolved palette for the active theme + colour mode. */
  palette: MarkerTokenPalette;
  /** Visibility keys the user has hidden (shared with the metadata tab). */
  hiddenLanes: readonly string[];
  /** Namespaces the user has opted into seeing candidate content for. */
  candidateLanes: readonly string[];
  /**
   * A lane a deep link asked to show (`?lane=`), by namespace.
   *
   * The hinted lane's PRODUCTION bar is mounted even when the budget is full and shown
   * even when the user hid it, without touching the saved preference: the link is a
   * request to look at this lane now, not an edit to the user's settings. It never
   * reveals candidate content the user has not opted into — a link must not show an
   * unapproved draft as if approved. The hint is a hint: a lane the asset does not have
   * mounts nothing.
   */
  laneHint?: string | null;
  budget?: number;
}

export interface MarkerBarSelection {
  /** Bars to mount, in server order, capped by the budget. */
  specs: MarkerBarSpec[];
  /**
   * True when `laneHint` forced a bar the user had hidden onto the player, so the UI can
   * say "shown from link" rather than let the bar's presence contradict the 👁 state.
   */
  hintRevealedHidden: boolean;
  /**
   * Bars that qualified but did not fit.
   *
   * Surfaced rather than silently dropped so the UI can say how many lanes are
   * withheld. A cap the user cannot see is indistinguishable from missing data.
   */
  deferred: MarkerBar[];
  /** Bars excluded because the user hid them or has not opted into candidates. */
  hidden: MarkerBar[];
}

/**
 * Is this bar one the user currently wants to see?
 *
 * Two independent axes, both shared with the Segment Metadata tab so the two
 * surfaces cannot disagree:
 *
 * * the 👁 toggle, keyed on the server's `visibilityKey`;
 * * the candidate opt-in, keyed on the NAMESPACE — a lane's bars share one
 *   alias decision, so opting in per level would let one level show approved
 *   content while another showed a draft.
 */
export function isMarkerBarWanted(
  bar: MarkerBar,
  hiddenLanes: readonly string[],
  candidateLanes: readonly string[]
): boolean {
  if (hiddenLanes.includes(bar.visibilityKey)) return false;
  if (bar.alias === 'candidate' && !candidateLanes.includes(bar.namespace)) return false;
  return true;
}

/**
 * Project the server's bars into mountable specs.
 *
 * Order is the server's — already sorted by `(groupOrder, group, order,
 * namespace, alias)` with production ahead of its candidate sibling — so the
 * budget cut takes the most significant lanes and a candidate can never
 * displace the approved content of the same lane.
 */
export function selectMarkerBars(
  bars: readonly MarkerBar[],
  options: MarkerBarSelectionOptions
): MarkerBarSelection {
  const { palette, hiddenLanes, candidateLanes, laneHint } = options;
  // A non-finite or negative budget would silently mount nothing (or everything);
  // clamp rather than trust a caller-computed number.
  const budget = Math.max(0, Math.floor(options.budget ?? MARKER_BAR_MOUNT_BUDGET));

  const specs: MarkerBarSpec[] = [];
  const deferred: MarkerBar[] = [];
  const hidden: MarkerBar[] = [];
  let hintRevealedHidden = false;

  const isHinted = (bar: MarkerBar) =>
    Boolean(laneHint) && bar.namespace === laneHint && bar.alias === 'production';

  for (const bar of bars) {
    const hinted = isHinted(bar);
    if (!isMarkerBarWanted(bar, hiddenLanes, candidateLanes)) {
      if (!hinted) {
        hidden.push(bar);
        continue;
      }
      hintRevealedHidden = true;
    }
    if (specs.length >= budget && !hinted) {
      deferred.push(bar);
      continue;
    }
    specs.push(toSpec(bar, palette));
  }

  return { specs, deferred, hidden, hintRevealedHidden };
}

/**
 * One bar's registry spec.
 *
 * Colour resolves to a CONCRETE string here: Konva cannot read a CSS custom
 * property, and the registry bakes the colour into the track at creation.
 *
 * A candidate shares its production sibling's colour deliberately — a different
 * colour would read as "different lane", where the intent is "same lane,
 * unapproved state". The provisional treatment is what distinguishes them.
 */
function toSpec(bar: MarkerBar, palette: MarkerTokenPalette): MarkerBarSpec {
  return {
    id: bar.id,
    label: bar.label,
    color: resolveMarkerColor(
      {
        colorToken: bar.colorToken,
        colorHue: bar.colorHue,
        colorOverride: bar.colorOverride,
      },
      palette
    ),
    // Everything mounted is meant to be seen — see the module docstring.
    visible: true,
    // A candidate bar keeps its production sibling's token and hue and is
    // distinguished by treatment instead. Without this the canvas painted
    // an unapproved draft identically to approved content.
    provisional: bar.alias === 'candidate',
  };
}
