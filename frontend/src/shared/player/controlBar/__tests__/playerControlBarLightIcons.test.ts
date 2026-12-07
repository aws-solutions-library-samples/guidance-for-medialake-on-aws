/**
 * The light-theme control-bar icons are generated from Omakase's own default SVGs
 * (scripts/generate-player-light-icons.mjs). These checks fail when an Omakase upgrade
 * redraws or renames an icon and the checked-in CSS was not regenerated, and they keep the
 * old brightness filter from coming back.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
  ICON_CLASSES,
  LIBRARY_CSS,
  OUTPUT_CSS,
  readDefaultIcons,
  renderLightIconsCss,
} from '../../../../../scripts/generate-player-light-icons.mjs';

const libraryCss = readFileSync(LIBRARY_CSS, 'utf8');
const checkedIn = readFileSync(OUTPUT_CSS, 'utf8');

describe('player control bar light-theme icons', () => {
  it('matches what the generator produces from the installed Omakase stylesheet', () => {
    // If this fails after an Omakase upgrade: node scripts/generate-player-light-icons.mjs
    expect(checkedIn).toBe(renderLightIconsCss(libraryCss));
  });

  it('sets a documented --omakase-*-icon variable for every icon the bar shows', () => {
    const icons = readDefaultIcons(libraryCss);
    expect(icons).toHaveLength(ICON_CLASSES.length);
    for (const { variable } of icons) {
      expect(checkedIn).toContain(`  ${variable}: url(`);
    }
  });

  it('only darkens the icon fill and keeps white mask shapes', () => {
    expect(checkedIn).not.toContain("fill='%23FFFFFF'");
    // The captions icon draws through a luminance mask, which must stay white.
    expect(checkedIn).toMatch(/--omakase-captions-on-icon: url\("[^"]*%3cmask[^"]*fill='white'/i);
  });

  it('is scoped to the light theme and the standalone bar', () => {
    expect(checkedIn).toContain(':root.light .ml-player-control-bar {');
  });

  it('no longer flattens icons with a filter', () => {
    const css = readFileSync(OUTPUT_CSS.replace('-light-icons.css', '.css'), 'utf8');
    expect(css).not.toMatch(/filter:\s*brightness/);
  });
});
