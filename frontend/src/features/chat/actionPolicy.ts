/**
 * How proposed actions behave: which apply themselves, and which replace another.
 *
 * Two policies live here because both answer "what does the user have to click?"
 * — one removes a click that confirms nothing, the other removes a card that has
 * already been overtaken.
 *
 * Response Action cards are review-then-apply by default: the
 * agent proposes, the user clicks Apply, and the action runs with the user's own
 * session. That default stands for anything that WRITES — a pipeline run, a bulk
 * tag, a saved derivative — because an unattended countdown on a write is a
 * change nobody agreed to.
 *
 * Pure navigation is the one exception. "Take me to the asset" is the user's own
 * instruction restated, moving the page changes no data, and the browser Back
 * button undoes it completely. Making them click Apply to go where they just
 * asked to go is a confirmation step with nothing to confirm, so these types run
 * themselves after a visible countdown the user can cut short (Apply) or stop
 * outright (Cancel).
 *
 * The list is deliberately short, and the test for adding to it is not "is this
 * convenient" but "is this reversible by the browser alone, and does it write
 * nothing". `set_filter`, `select_rows` and `update_selection` fail the second
 * half of that in spirit — they replace the working set the user is reasoning
 * about — so they stay manual even though they touch no server state.
 */

import type { ResponseActionType } from './types';

/** How long a navigational card counts down before applying itself. */
export const AUTO_APPLY_DELAY_MS = 3000;

/**
 * Action types that apply themselves after {@link AUTO_APPLY_DELAY_MS}.
 *
 * `navigate` moves the router; `open_drawer` opens a panel over the current
 * page. Both are view changes the user can walk back unaided.
 */
const AUTO_APPLY_ACTION_TYPES: ReadonlySet<ResponseActionType> = new Set([
  'navigate',
  'open_drawer',
]);

/**
 * The countdown for one action, or `undefined` when it must be applied by hand.
 *
 * Returns `undefined` for a resolved card too: a card that already applied,
 * dismissed or failed has nothing left to count down to, and re-arming one is
 * how a dismissed navigation would fire anyway.
 */
export function autoApplyDelayFor(action: {
  actionType: ResponseActionType | string;
  outcome?: string;
}): number | undefined {
  if (action.outcome && action.outcome !== 'pending') return undefined;
  return AUTO_APPLY_ACTION_TYPES.has(action.actionType as ResponseActionType)
    ? AUTO_APPLY_DELAY_MS
    : undefined;
}

// Supersession — collapsing a refined proposal onto the one it replaces

/**
 * The pathname an action type lands the user on when applied, for types that
 * navigate as PART of doing their job (see ChatPanel.handleApplyAction).
 *
 * This exists so a refinement can be recognised: the agent building a pipeline
 * tends to propose "go to the canvas" and then, a beat later, "here are the
 * nodes" — and the second already goes to the canvas itself, which makes the
 * first a click that accomplishes a strict subset of the second.
 */
const ARRIVAL_PATH: Partial<Record<ResponseActionType, string>> = {
  apply_canvas_change_set: '/workflows/canvas',
  create_workflow: '/workflows/canvas',
  bulk_tag: '/assets',
};

/** Strip the query string and any trailing slash so two paths compare by route. */
function normalizePath(path: string): string {
  const [pathname] = path.split('?');
  return pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname;
}

/**
 * The app route a `navigate` payload names, or `null` when it names none.
 *
 * The seeded schema calls the field `target_path`; `path` is the pre-registry
 * name and is still read. The agent writes the value itself, so it is made
 * app-absolute here: without a leading slash the router resolves it against the
 * current location (`assets/abc` from `/search` lands on `/search/assets/abc`),
 * and a full URL is accepted only for this origin, never followed off-site.
 */
export function navigateTarget(payload: Record<string, unknown> | undefined): string | null {
  const value = payload?.target_path ?? payload?.path;
  const raw = typeof value === 'string' ? value.trim() : '';
  if (!raw) return null;
  if (/^[a-z][a-z\d+.-]*:/i.test(raw) || raw.startsWith('//')) {
    let url: URL;
    try {
      url = new URL(raw, window.location.origin);
    } catch {
      return null;
    }
    if (url.origin !== window.location.origin) return null;
    return `${url.pathname}${url.search}`;
  }
  return raw.startsWith('/') ? raw : `/${raw}`;
}

/**
 * Where a `navigate` action would actually take the user.
 *
 * Applies the same `/workflows` → `/workflows/canvas` rewrite that
 * ChatPanel.handleApplyAction does, so the comparison is against the real
 * destination rather than the literal payload — otherwise a "create" navigation
 * carrying `/workflows` looks like the list page and no refinement is spotted.
 */
function navigateDestination(action: {
  actionType: ResponseActionType | string;
  payload?: Record<string, unknown>;
}): string | null {
  if (action.actionType !== 'navigate') return null;
  const raw = navigateTarget(action.payload);
  if (!raw) return null;
  const rewritten = raw === '/workflows' && action.payload?.workflow ? '/workflows/canvas' : raw;
  return normalizePath(rewritten);
}

/**
 * True when *incoming* replaces *existing* and only the newer card should show.
 *
 * Two rules, both narrow on purpose:
 *
 * 1. **One destination.** A navigation supersedes a pending navigation. The user
 *    cannot end up on two pages, so a second proposal is a correction of the
 *    first, never a set to choose from.
 * 2. **A subsuming action beats a bare trip to the same place.** When an action
 *    that navigates-on-apply arrives, a pending `navigate` to that same pathname
 *    is redundant — applying the newcomer goes there anyway and then does the
 *    rest.
 *
 * Only a `navigate` is ever superseded. That is the load-bearing restriction:
 * two `apply_canvas_change_set` proposals are ADDITIVE (the agent is told a
 * single node is a fine incremental change set), so collapsing them onto the
 * latest would silently drop nodes the user asked for. Likewise a
 * `select_workflow` choice list, and repeated `bulk_tag` / `trigger_pipeline` /
 * `save_media_result` proposals, are genuine multiples and all stay.
 */
export function supersedes(
  incoming: { actionType: ResponseActionType | string; payload?: Record<string, unknown> },
  existing: {
    actionType: ResponseActionType | string;
    payload?: Record<string, unknown>;
    outcome?: string;
  }
): boolean {
  // An applied or dismissed card is a record of what happened, not a proposal
  // competing with this one.
  if (existing.outcome && existing.outcome !== 'pending') return false;
  if (existing.actionType !== 'navigate') return false;

  // Rule 1.
  if (incoming.actionType === 'navigate') return true;

  // Rule 2.
  const arrival = ARRIVAL_PATH[incoming.actionType as ResponseActionType];
  if (!arrival) return false;
  return navigateDestination(existing) === normalizePath(arrival);
}

/**
 * The pending list with everything *incoming* supersedes removed.
 *
 * Superseded cards are dropped rather than shown struck through: the transcript
 * already carries a "Proposed Action" line per action, so the record survives
 * without leaving a stale button the user could still click. Dropping one also
 * disarms its auto-apply countdown — without this, a superseded navigation would
 * fire on its own three seconds later and move the page out from under the card
 * that replaced it.
 */
export function withoutSuperseded<
  T extends {
    actionType: ResponseActionType | string;
    payload?: Record<string, unknown>;
    outcome?: string;
  },
>(
  pending: readonly T[],
  incoming: { actionType: ResponseActionType | string; payload?: Record<string, unknown> }
): T[] {
  return pending.filter((existing) => !supersedes(incoming, existing));
}
