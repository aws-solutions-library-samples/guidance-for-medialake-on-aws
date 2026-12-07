/**
 * Anchor resolution: explicit anchors first, then the page-header fallback for
 * pages that hand-roll their title block instead of using PageHeader.
 */

import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { findAnchor } from '../dom';

const realRect = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
  HTMLElement.prototype.getBoundingClientRect = function () {
    const hidden = this.hasAttribute('data-hidden');
    const tall = this.hasAttribute('data-tall');
    return { width: hidden ? 0 : 100, height: hidden ? 0 : tall ? 900 : 20 } as DOMRect;
  };
});
afterEach(() => {
  HTMLElement.prototype.getBoundingClientRect = realRect;
  document.body.innerHTML = '';
});

describe('findAnchor', () => {
  it('prefers an explicit visible anchor and skips hidden duplicates', () => {
    document.body.innerHTML =
      '<div data-onboarding="x" data-hidden id="a"></div><div data-onboarding="x" id="b"></div>';
    expect(findAnchor('x')?.id).toBe('b');
  });

  it("falls back to the h1's title row for page-header on pages without PageHeader", () => {
    // The page wrapper is taller than a third of the viewport: that is content, not
    // header, so the walk stops at the title row beneath it.
    document.body.innerHTML =
      '<main><div id="page" data-tall><div id="title-row"><h1>Assets</h1><p>desc</p></div><div>grid</div></div></main>';
    expect(findAnchor('page-header')?.id).toBe('title-row');
  });

  it('stops at a <header> element', () => {
    document.body.innerHTML =
      '<main><div id="page"><header id="hdr"><div><h1>Review</h1></div></header><div>list</div></div></main>';
    expect(findAnchor('page-header')?.id).toBe('hdr');
  });

  it('prefers a real page-header anchor over the fallback', () => {
    document.body.innerHTML =
      '<main><div data-onboarding="page-header" id="real"><h1>Users</h1></div></main>';
    expect(findAnchor('page-header')?.id).toBe('real');
  });

  it('returns null when neither an anchor nor an h1 exists', () => {
    document.body.innerHTML = '<main><p>nothing</p></main>';
    expect(findAnchor('page-header')).toBeNull();
    expect(findAnchor('missing')).toBeNull();
  });
});
