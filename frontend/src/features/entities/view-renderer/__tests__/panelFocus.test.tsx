/** Focus returns to the header control when the opening element is gone. */
import { afterEach, describe, expect, it } from 'vitest';
import { rememberedTab, restorePanelFocus, TAB_STORAGE } from '../activity/panelState';

afterEach(() => {
  document.body.innerHTML = '';
  window.localStorage.clear();
});

describe('rememberedTab', () => {
  it('opens on Provenance when nothing was chosen: the page no longer states it', () => {
    expect(rememberedTab()).toBe('origin');
  });

  it('keeps opening on Activity for a reader who picked it', () => {
    window.localStorage.setItem(TAB_STORAGE, 'activity');
    expect(rememberedTab()).toBe('activity');
  });

  it('falls back to Provenance for a value it does not know', () => {
    window.localStorage.setItem(TAB_STORAGE, 'something-else');
    expect(rememberedTab()).toBe('origin');
  });
});

function mountHeader() {
  document.body.innerHTML = `
    <button data-testid="header-action-activity">Provenance &amp; activity</button>
    <button data-testid="header-action-overflow" aria-label="more">⋯</button>
    <button id="other">other</button>`;
  return {
    header: document.querySelector<HTMLElement>('[data-testid="header-action-activity"]')!,
    overflow: document.querySelector<HTMLElement>('[data-testid="header-action-overflow"]')!,
    other: document.querySelector<HTMLElement>('#other')!,
  };
}

describe('restorePanelFocus', () => {
  it('returns focus to the trigger while it is still in the page', () => {
    const { other } = mountHeader();
    expect(restorePanelFocus(other)).toBe(true);
    expect(document.activeElement).toBe(other);
  });

  it('falls back to the header control when the ⋯ menu item that opened it was unmounted', () => {
    const { header } = mountHeader();
    const menuItem = document.createElement('div');
    menuItem.tabIndex = 0;
    document.body.append(menuItem);
    menuItem.remove();
    expect(restorePanelFocus(menuItem)).toBe(true);
    expect(document.activeElement).toBe(header);
  });

  it('falls back to the header control for a deep link (no trigger)', () => {
    const { header } = mountHeader();
    expect(restorePanelFocus(null)).toBe(true);
    expect(document.activeElement).toBe(header);
  });

  it('ignores document.body as a trigger', () => {
    const { header } = mountHeader();
    expect(restorePanelFocus(document.body)).toBe(true);
    expect(document.activeElement).toBe(header);
  });

  it('uses the ⋯ button when the header control is not drawn', () => {
    const { overflow, header } = mountHeader();
    header.remove();
    expect(restorePanelFocus(null)).toBe(true);
    expect(document.activeElement).toBe(overflow);
  });

  it('reports false when nothing can take focus', () => {
    document.body.innerHTML = '';
    expect(restorePanelFocus(null)).toBe(false);
  });
});
