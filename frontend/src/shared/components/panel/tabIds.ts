/**
 * Helpers for deriving stable DOM ids that wire tabs to their tab panels.
 * Kept in a dedicated module (separate from the component file) so fast refresh
 * can treat the component file as component-only.
 */

/** Build the DOM id for a tab button. */
export function getPanelTabId(idPrefix: string, tabId: string): string {
  return `${idPrefix}-tab-${tabId}`;
}

/** Build the DOM id for a tab panel controlled by a tab. */
export function getPanelTabPanelId(idPrefix: string, tabId: string): string {
  return `${idPrefix}-tabpanel-${tabId}`;
}
