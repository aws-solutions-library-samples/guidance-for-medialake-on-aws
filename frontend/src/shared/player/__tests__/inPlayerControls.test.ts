/**
 * The DEFAULT theme's own bar, adjusted through the library's documented surface: its
 * ten-frame buttons become N-second skips, and a hidden standalone ControlBar supplies
 * Omakase's keyboard shortcuts (the in-player chroming has none).
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
  installOmakaseShortcuts,
  retargetSkipButtons,
  shortcutsIds,
  shortcutsTemplateHtml,
  SHORTCUTS_ID_PREFIX,
  TEN_FRAME_BUTTON_SELECTORS,
} from '../inPlayerControls';

function chromingWith(...selectors: string[]) {
  const elements = new Map(
    selectors.map((selector) => [selector, document.createElement('omakase-time-skip-button')])
  );
  return {
    elements,
    getPlayerChromingElement: vi.fn((selector: string) => elements.get(selector)),
  };
}

describe('retargetSkipButtons', () => {
  it('turns both ten-frame buttons into N-second skips', () => {
    const chroming = chromingWith(
      TEN_FRAME_BUTTON_SELECTORS.backward,
      TEN_FRAME_BUTTON_SELECTORS.forward
    );
    expect(retargetSkipButtons(chroming, 10)).toBe(true);
    const back = chroming.elements.get(TEN_FRAME_BUTTON_SELECTORS.backward)!;
    const fwd = chroming.elements.get(TEN_FRAME_BUTTON_SELECTORS.forward)!;
    expect([back.getAttribute('unit'), back.getAttribute('amount')]).toEqual(['second', '-10']);
    expect([fwd.getAttribute('unit'), fwd.getAttribute('amount')]).toEqual(['second', '10']);
  });

  it('reports a chroming that is not built yet, so the caller retries', () => {
    expect(retargetSkipButtons(chromingWith(TEN_FRAME_BUTTON_SELECTORS.forward), 10)).toBe(false);
    expect(retargetSkipButtons(undefined, 10)).toBe(false);
  });

  it('does nothing for a non-positive duration', () => {
    const chroming = chromingWith(
      TEN_FRAME_BUTTON_SELECTORS.backward,
      TEN_FRAME_BUTTON_SELECTORS.forward
    );
    expect(retargetSkipButtons(chroming, 0)).toBe(false);
    expect(chroming.getPlayerChromingElement).not.toHaveBeenCalled();
  });
});

describe('shortcutsTemplateHtml', () => {
  it('lists every component whose Omakase shortcut we use', () => {
    const html = shortcutsTemplateHtml([0.5, 1, 2]);
    for (const tag of [
      'omakase-play-button',
      'omakase-home-button',
      'omakase-end-button',
      'omakase-rewind-and-play-button',
      'omakase-play-and-rewind-button',
      'omakase-mute-button',
      'omakase-captions-toggle',
      'omakase-playback-rate-selector',
      'omakase-time-toggle',
      'omakase-fullscreen-button',
    ]) {
      expect(html).toContain(`<${tag}`);
    }
    for (const amount of ['-1', '1', '-10', '10']) {
      expect(html).toContain(`unit="frame" amount="${amount}"`);
    }
    expect(html).toContain('rates="0.5,1,2"');
  });

  it('drops anything but positive numbers from the rates (the string is markup)', () => {
    const html = shortcutsTemplateHtml([1, Number.NaN, -2, 2]);
    expect(html).toContain('rates="1,2"');
  });
});

describe('installOmakaseShortcuts', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  class FakeControlBar {
    static instances: FakeControlBar[] = [];
    destroy = vi.fn();
    constructor(
      public config: Record<string, unknown>,
      public player: unknown
    ) {
      FakeControlBar.instances.push(this);
    }
  }

  it('builds a hidden, shortcut-only bar wired to the player', () => {
    const player = {};
    installOmakaseShortcuts(
      player,
      { playerId: 'omakase-player-a', playbackRates: [1, 2] },
      { ControlBar: FakeControlBar }
    );
    const bar = FakeControlBar.instances[FakeControlBar.instances.length - 1];
    const { containerId, templateId } = shortcutsIds('omakase-player-a');
    expect(bar.player).toBe(player);
    expect(bar.config).toEqual({
      controlBarHTMLElementId: containerId,
      templateHTMLElementId: templateId,
      theme: 'DEFAULT',
      keyboardShortcutsEnabled: true,
    });
    const container = document.getElementById(containerId)!;
    expect(container.hidden).toBe(true);
    expect(container.getAttribute('aria-hidden')).toBe('true');
    expect((document.getElementById(templateId) as HTMLTemplateElement).innerHTML).toContain(
      'omakase-play-button'
    );
  });

  it('keeps its ids off the player stylesheet\u2019s [id^="omakase-player-"] rule', () => {
    const { containerId, templateId } = shortcutsIds('omakase-player-a');
    for (const id of [containerId, templateId]) {
      expect(id.startsWith(SHORTCUTS_ID_PREFIX)).toBe(true);
      expect(id.startsWith('omakase-player-')).toBe(false);
    }
  });

  it('tears down once: destroys the bar and removes its elements', () => {
    const dispose = installOmakaseShortcuts(
      {},
      { playerId: 'p', playbackRates: [1] },
      { ControlBar: FakeControlBar }
    );
    const bar = FakeControlBar.instances[FakeControlBar.instances.length - 1];
    dispose();
    dispose();
    expect(bar.destroy).toHaveBeenCalledTimes(1);
    expect(document.getElementById(shortcutsIds('p').containerId)).toBeNull();
    expect(document.getElementById(shortcutsIds('p').templateId)).toBeNull();
  });

  it('replaces a leftover bar for the same player id instead of stacking a second', () => {
    installOmakaseShortcuts(
      {},
      { playerId: 'p', playbackRates: [1] },
      { ControlBar: FakeControlBar }
    );
    installOmakaseShortcuts(
      {},
      { playerId: 'p', playbackRates: [1] },
      { ControlBar: FakeControlBar }
    );
    expect(document.querySelectorAll(`#${shortcutsIds('p').containerId}`)).toHaveLength(1);
  });

  it('reports a library that cannot build the bar and leaves no elements behind', () => {
    const onError = vi.fn();
    class Broken {
      constructor() {
        throw new Error('no media controller');
      }
      destroy() {}
    }
    const dispose = installOmakaseShortcuts(
      {},
      { playerId: 'p', playbackRates: [1] },
      { ControlBar: Broken, onError }
    );
    expect(onError).toHaveBeenCalledWith(
      '[inPlayerControls] keyboard shortcuts unavailable',
      expect.any(Error)
    );
    expect(document.getElementById(shortcutsIds('p').containerId)).toBeNull();
    expect(() => dispose()).not.toThrow();
  });

  it('reports a teardown failure but still removes its elements', () => {
    const onError = vi.fn();
    const dispose = installOmakaseShortcuts(
      {},
      { playerId: 'p', playbackRates: [1] },
      { ControlBar: FakeControlBar, onError }
    );
    FakeControlBar.instances[FakeControlBar.instances.length - 1].destroy.mockImplementation(() => {
      throw new Error('already gone');
    });
    dispose();
    expect(onError).toHaveBeenCalledWith(
      '[inPlayerControls] shortcut bar teardown failed',
      expect.any(Error)
    );
    expect(document.getElementById(shortcutsIds('p').containerId)).toBeNull();
  });
});
