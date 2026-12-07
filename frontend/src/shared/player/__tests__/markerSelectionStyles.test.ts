/**
 * The document-level copy of the selected-marker treatment, used by the standalone
 * control bar whose marker bars live in light DOM (the chroming's are in a shadow root).
 */
import { afterEach, describe, expect, it } from 'vitest';
import {
  MARKER_SELECTION_CSS,
  installDocumentMarkerSelectionStyles,
  scopeSelectionCss,
} from '../markerSelectionStyles';

const ID = 'ml-marker-selection-styles-document';

afterEach(() => document.getElementById(ID)?.remove());

describe('scopeSelectionCss', () => {
  it('prefixes every selector of every rule, including grouped ones', () => {
    const scoped = scopeSelectionCss('.a .b,\n.c { color: red; }\n.d { opacity: 0; }', '.scope');
    expect(scoped).toContain('.scope .a .b,\n.scope .c {');
    expect(scoped).toContain('.scope .d {');
    expect(scoped).toContain('color: red;');
  });

  it('leaves no unscoped selector in the real treatment', () => {
    const scoped = scopeSelectionCss(MARKER_SELECTION_CSS, '.ml-player-control-bar');
    const selectors = scoped
      .split('}')
      .map((block) => block.split('{')[0])
      .flatMap((head) => head.split(','))
      .map((selector) => selector.trim())
      .filter(Boolean);
    expect(selectors.length).toBeGreaterThan(5);
    for (const selector of selectors) {
      expect(selector.startsWith('.ml-player-control-bar ')).toBe(true);
    }
    // Comments are dropped, declarations survive.
    expect(scoped).not.toContain('/*');
    expect(scoped).toContain('--marker-selection-fill');
  });
});

describe('installDocumentMarkerSelectionStyles', () => {
  it('installs one scoped stylesheet in the document head, once', () => {
    installDocumentMarkerSelectionStyles('.bar');
    installDocumentMarkerSelectionStyles('.bar');
    const styles = document.head.querySelectorAll(`#${ID}`);
    expect(styles).toHaveLength(1);
    expect(styles[0].textContent).toContain('.bar .active-marker');
  });
});
