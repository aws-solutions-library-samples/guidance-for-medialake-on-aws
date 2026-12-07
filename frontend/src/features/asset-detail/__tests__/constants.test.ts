/**
 * Left-rail tab domain.
 *
 * Right-rail normalization is covered in `rightPanelTabs.test.ts`.
 *
 * The lane-palette slot tests that used to live here are gone with the slot
 * model itself: lane colour is now a semantic token resolved against the theme
 * (`config/marker-tokens.ts` + `config/marker-colors.ts`), and its invariants
 * are pinned in `config/__tests__/marker-tokens.test.ts` and
 * `config/__tests__/marker-colors.test.ts`.
 */
import { describe, it, expect } from 'vitest';
import { LEFT_PANEL_TAB_IDS, normalizeLeftPanelTab } from '../constants';

describe('left-panel tab domain', () => {
  it('exposes the four object-world tabs in order', () => {
    expect(LEFT_PANEL_TAB_IDS).toEqual(['files', 'embedded', 'pipelines', 'related']);
  });

  it('defaults legacy/unknown values to files', () => {
    expect(normalizeLeftPanelTab('technical')).toBe('files');
    expect(normalizeLeftPanelTab(undefined)).toBe('files');
    expect(normalizeLeftPanelTab('pipelines')).toBe('pipelines');
  });
});
