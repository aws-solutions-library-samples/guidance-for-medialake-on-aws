/**
 * Agents layout rules: panel widths, the viewport modes, and what the browser keeps (by user and
 * tenant, never on the server).
 */
import { beforeEach, describe, expect, it } from 'vitest';
import {
  clampResultsWidth,
  clampSessionsWidth,
  DEFAULT_LAYOUT,
  layoutStorageKey,
  loadLayout,
  MAX_CLOSED,
  modeForWidth,
  RESULTS_WIDTH,
  saveLayout,
  SESSIONS_WIDTH,
  stepWidth,
} from '@/spaces/agents/src/layoutPrefs';

describe('widths', () => {
  it('keeps the sessions panel between 232 and 360, 272 by default', () => {
    expect(SESSIONS_WIDTH).toMatchObject({ min: 232, max: 360, initial: 272, rail: 56 });
    expect(clampSessionsWidth(100)).toBe(232);
    expect(clampSessionsWidth(300)).toBe(300);
    expect(clampSessionsWidth(900)).toBe(360);
    expect(clampSessionsWidth(Number.NaN)).toBe(272);
  });

  it('keeps the results panel between 360 and 60% of the window, 480 by default', () => {
    expect(RESULTS_WIDTH).toMatchObject({ min: 360, initial: 480 });
    expect(clampResultsWidth(100, 1920)).toBe(360);
    expect(clampResultsWidth(1500, 1920)).toBe(1152);
    expect(clampResultsWidth(700, 1920)).toBe(700);
    // A narrow window cannot go below the minimum.
    expect(clampResultsWidth(500, 500)).toBe(360);
    expect(clampResultsWidth(Number.NaN, 1920)).toBe(480);
  });

  it('steps a width by 16, by 48 with Shift, and to the ends with Home and End', () => {
    expect(stepWidth(272, 'ArrowRight', false, 232, 360)).toBe(288);
    expect(stepWidth(272, 'ArrowLeft', false, 232, 360)).toBe(256);
    expect(stepWidth(272, 'ArrowRight', true, 232, 360)).toBe(320);
    expect(stepWidth(350, 'ArrowRight', false, 232, 360)).toBe(360);
    expect(stepWidth(240, 'ArrowLeft', true, 232, 360)).toBe(232);
    expect(stepWidth(272, 'Home', false, 232, 360)).toBe(232);
    expect(stepWidth(272, 'End', false, 232, 360)).toBe(360);
    expect(stepWidth(272, 'a', false, 232, 360)).toBeNull();
  });
});

describe('modes', () => {
  it('is a phone under 768, compact from 768 to 1279, wide from 1280', () => {
    expect([0, 390, 767].map(modeForWidth)).toEqual(['phone', 'phone', 'phone']);
    expect([768, 1024, 1279].map(modeForWidth)).toEqual(['compact', 'compact', 'compact']);
    expect([1280, 1484, 1920].map(modeForWidth)).toEqual(['wide', 'wide', 'wide']);
  });
});

describe('what the browser keeps', () => {
  beforeEach(() => localStorage.clear());

  it('keys by user and tenant', () => {
    expect(layoutStorageKey('u1', 't1')).not.toBe(layoutStorageKey('u1', 't2'));
    expect(layoutStorageKey('u1', 't1')).not.toBe(layoutStorageKey('u2', 't1'));
    expect(layoutStorageKey('u1', undefined)).not.toBe(layoutStorageKey('u1', 't1'));
    // Ids that contain the separator cannot make two people share a key.
    expect(layoutStorageKey('a:b', 'c')).not.toBe(layoutStorageKey('a', 'b:c'));
  });

  it('gives the defaults when nothing is kept', () => {
    expect(loadLayout(layoutStorageKey('u1', 't1'), 1920)).toEqual(DEFAULT_LAYOUT);
  });

  it('round-trips what was saved', () => {
    const key = layoutStorageKey('u1', 't1');
    const saved = {
      sessionsWidth: 300,
      resultsWidth: 600,
      rail: true,
      closedResults: ['s1', 's2'],
      closedFolders: ['f-1'],
    };
    saveLayout(key, saved);
    expect(loadLayout(key, 1920)).toEqual(saved);
    expect(loadLayout(layoutStorageKey('u1', 't2'), 1920)).toEqual(DEFAULT_LAYOUT);
  });

  it('clamps stored widths to today\u2019s limits', () => {
    const key = layoutStorageKey('u1', 't1');
    localStorage.setItem(
      key,
      JSON.stringify({ sessionsWidth: 5000, resultsWidth: 5000, rail: false, closedResults: [] })
    );
    expect(loadLayout(key, 1000)).toMatchObject({ sessionsWidth: 360, resultsWidth: 600 });
  });

  it('survives broken, odd or hostile stored values', () => {
    const key = layoutStorageKey('u1', 't1');
    for (const raw of [
      '{not json',
      'null',
      '"x"',
      '[]',
      JSON.stringify({ sessionsWidth: 'wide', resultsWidth: null, rail: 'yes', closedResults: 7 }),
      JSON.stringify({ closedResults: [1, {}, null, 's1', 's1'] }),
    ]) {
      localStorage.setItem(key, raw);
      const layout = loadLayout(key, 1920);
      expect(layout.sessionsWidth).toBe(272);
      expect(layout.resultsWidth).toBe(480);
      expect(typeof layout.rail).toBe('boolean');
      expect(layout.closedResults.every((x) => typeof x === 'string')).toBe(true);
    }
    localStorage.setItem(key, JSON.stringify({ closedResults: [1, {}, null, 's1', 's1'] }));
    expect(loadLayout(key, 1920).closedResults).toEqual(['s1']);
  });

  it('reads the folded folders defensively: garbage becomes none', () => {
    const key = layoutStorageKey('u1', 't1');
    for (const closedFolders of [7, 'f-1', { a: 1 }, null, [1, {}, null, '']]) {
      localStorage.setItem(key, JSON.stringify({ closedFolders }));
      expect(loadLayout(key, 1920).closedFolders).toEqual([]);
    }
    localStorage.setItem(key, JSON.stringify({ closedFolders: [1, 'f-1', 'f-1', 'f-2'] }));
    expect(loadLayout(key, 1920).closedFolders).toEqual(['f-1', 'f-2']);
    localStorage.removeItem(key);
    expect(loadLayout(key, 1920).closedFolders).toEqual([]);
  });

  it('keeps the folded folders in this browser only, by user and tenant', () => {
    saveLayout(layoutStorageKey('u1', 't1'), { ...DEFAULT_LAYOUT, closedFolders: ['f-1'] });
    expect(loadLayout(layoutStorageKey('u1', 't1'), 1920).closedFolders).toEqual(['f-1']);
    expect(loadLayout(layoutStorageKey('u1', 't2'), 1920).closedFolders).toEqual([]);
    expect(loadLayout(layoutStorageKey('u2', 't1'), 1920).closedFolders).toEqual([]);
  });

  it('keeps the newest closed-panel ids and drops the oldest past the cap', () => {
    const key = layoutStorageKey('u1', 't1');
    const many = Array.from({ length: MAX_CLOSED + 10 }, (_, i) => `s${i}`);
    saveLayout(key, { ...DEFAULT_LAYOUT, closedResults: many });
    const back = loadLayout(key, 1920).closedResults;
    expect(back).toHaveLength(MAX_CLOSED);
    expect(back[back.length - 1]).toBe(`s${MAX_CLOSED + 9}`);
  });

  it('does not throw when storage refuses to write or read', () => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = () => {
      throw new Error('quota');
    };
    try {
      expect(() => saveLayout(layoutStorageKey('u1', 't1'), DEFAULT_LAYOUT)).not.toThrow();
    } finally {
      Storage.prototype.setItem = original;
    }
  });
});
