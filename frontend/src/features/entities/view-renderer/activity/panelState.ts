/** Remembered state of the Provenance & activity panel (tab and width, per browser). */

export type ActivityPanelTab = 'origin' | 'activity' | 'identity';

export const TAB_STORAGE = 'ml.entity.activityPanel.tab';
export const WIDTH_STORAGE = 'ml.entity.activityPanel.width';
export const DEFAULT_WIDTH = 480;
export const MIN_WIDTH = 360;
export const MAX_WIDTH = 960;

/**
 * The tab the header control opens: the one last chosen, else Provenance.
 *
 * Provenance is the default because the panel is now the only place it is stated (the
 * page no longer carries a "created by" or a prompt line), so a first press has to
 * land on it. A reader who works in Activity keeps landing there once they pick it.
 *
 * `identity` is remembered like the others, but only counts for an entity that has the
 * tab (`hasIdentityTab`). The choice is per browser, not per entity, so a reader who last
 * worked in Identity on a person and then opens an organisation lands on Provenance
 * rather than on a tab that organisation does not have.
 */
export function rememberedTab(hasIdentityTab = false): ActivityPanelTab {
  try {
    const stored = window.localStorage.getItem(TAB_STORAGE);
    if (stored === 'activity') return 'activity';
    if (stored === 'identity' && hasIdentityTab) return 'identity';
    return 'origin';
  } catch {
    return 'origin';
  }
}

/**
 * The tab to draw for a requested one. A request for the Identity tab (a remembered
 * choice, a `?panel=identity` link) on an entity that has no such tab shows Provenance.
 */
export function effectiveTab(tab: ActivityPanelTab, hasIdentityTab: boolean): ActivityPanelTab {
  return tab === 'identity' && !hasIdentityTab ? 'origin' : tab;
}

export function rememberedWidth(): number {
  try {
    const value = Number(window.localStorage.getItem(WIDTH_STORAGE));
    return value >= MIN_WIDTH && value <= MAX_WIDTH ? value : DEFAULT_WIDTH;
  } catch {
    return DEFAULT_WIDTH;
  }
}

/** The header's Provenance & activity control, and the `⋯` button, in that order of preference. */
const FALLBACK_TRIGGERS = [
  '[data-testid="header-action-activity"]',
  '[data-testid="header-action-overflow"]',
];

/**
 * Put focus back where the panel was opened from.
 *
 * The recorded trigger is used only while it is still in the document. A `⋯` menu item is
 * unmounted the moment it is chosen, and a deep link (`?panel=`) has no trigger at all, so
 * both fall back to the header control instead of dropping focus on `<body>`.
 */
export function restorePanelFocus(trigger: HTMLElement | null): boolean {
  if (trigger?.isConnected && trigger !== document.body) {
    trigger.focus();
    if (document.activeElement === trigger) return true;
  }
  for (const selector of FALLBACK_TRIGGERS) {
    const el = document.querySelector<HTMLElement>(selector);
    if (el) {
      el.focus();
      if (document.activeElement === el) return true;
    }
  }
  return false;
}
