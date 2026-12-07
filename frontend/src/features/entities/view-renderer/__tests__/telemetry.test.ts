/**
 * Renderer telemetry — signal shapes and jsdom-safe degradation.
 *
 * All five signals are net-new: `utils/performanceMonitor.ts` is a
 * memory-leak detector with no marks, no measures and no emit path, so there was
 * nothing to extend. What matters under test is (a) each signal emits with the
 * right shape through `logger`, and (b) a missing browser API degrades silently
 * — telemetry may never throw during a render.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

import {
  markRegionComplete,
  markRegionStart,
  markSectionComplete,
  markSectionStart,
  observeContentRegionLcp,
  trackJumpChip,
  trackPivotNavigation,
  trackResolutionRung,
  trackVersionMismatch,
} from '../telemetry';

const CONTEXT = {
  entityId: 'ent-1',
  entityType: 'person',
  scope: 'tenant',
  version: 4,
  rung: 'tenant',
};

/** The single payload object a logger call carried. */
function payloadOf(call: unknown[] | undefined): Record<string, unknown> {
  return (call?.[1] ?? {}) as Record<string, unknown>;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe('region + section timings', () => {
  it('emits a region render-complete with the resolution identity attached', () => {
    markRegionStart('content-region', CONTEXT);
    markRegionComplete('content-region', CONTEXT);

    const call = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('region render complete')
    );
    expect(call).toBeDefined();
    expect(payloadOf(call)).toMatchObject({ region: 'content-region', ...CONTEXT });
    expect(typeof payloadOf(call).ms).toBe('number');
  });

  it('emits a per-section timing carrying the section id and component key', () => {
    markSectionStart('sec-1', CONTEXT);
    markSectionComplete('sec-1', 'metadata-table', CONTEXT);

    const call = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('section render complete')
    );
    expect(payloadOf(call)).toMatchObject({
      sectionId: 'sec-1',
      component: 'metadata-table',
      ...CONTEXT,
    });
  });

  /**
   * A measure with no matching start mark throws in browsers. It must be
   * reported as an unknown duration, not swallowed into a fabricated number and
   * not allowed to escape.
   */
  it('reports ms: null rather than throwing when the start mark is missing', () => {
    expect(() => markSectionComplete('never-started', 'timeline', CONTEXT)).not.toThrow();
    const call = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('section render complete')
    );
    expect(payloadOf(call).ms).toBeNull();
  });
});

describe('navigation + interaction signals', () => {
  it('emits a pivot navigation with both endpoints and what was clicked', () => {
    trackPivotNavigation({
      fromEntityId: 'ent-1',
      toEntityId: 'ent-2',
      via: 'relationship-row',
      relationshipType: 'appearsIn',
    });
    const call = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('pivot navigation')
    );
    expect(payloadOf(call)).toMatchObject({
      fromEntityId: 'ent-1',
      toEntityId: 'ent-2',
      via: 'relationship-row',
      relationshipType: 'appearsIn',
    });
  });

  /**
   * API only at first — the jump bar and its chips were built later,
   * which wired the call site. The emit path is pinned now so the signal is real
   * when the chips land.
   */
  it('emits jump-chip usage with the group id', () => {
    trackJumpChip('group-cast');
    const call = mockLogger.info.mock.calls.find(([msg]) => String(msg).includes('jump chip'));
    expect(payloadOf(call)).toMatchObject({ groupId: 'group-cast' });
  });
});

describe('resolution signals', () => {
  it('emits the resolution rung as the client counterpart to the server metric', () => {
    trackResolutionRung(CONTEXT);
    const call = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('resolution rung')
    );
    expect(payloadOf(call)).toMatchObject(CONTEXT);
  });

  it('emits a version mismatch at warn level with both sides and the refetch decision', () => {
    trackVersionMismatch({
      entityId: 'ent-1',
      entityType: 'person',
      echoedScope: 'tenant',
      echoedVersion: 5,
      resolvedScope: 'tenant',
      resolvedVersion: 4,
      refetched: true,
    });
    const call = mockLogger.warn.mock.calls.find(([msg]) =>
      String(msg).includes('version mismatch')
    );
    expect(payloadOf(call)).toMatchObject({
      echoedVersion: 5,
      resolvedVersion: 4,
      refetched: true,
    });
  });
});

describe('content-region LCP', () => {
  /**
   * jsdom implements no `largest-contentful-paint` entry type (and often no
   * `PerformanceObserver` at all), so under test this wires nothing and reports
   * nothing. The WIRING and the containment filter are what is pinned here — never
   * a value; the value is only observable in a real browser.
   */
  it('degrades to a no-op disposer when the entry type is unsupported', () => {
    const container = document.createElement('div');
    const dispose = observeContentRegionLcp(container, CONTEXT);
    expect(typeof dispose).toBe('function');
    expect(() => dispose()).not.toThrow();
    expect(mockLogger.info).not.toHaveBeenCalled();
  });

  it('does nothing at all without a container element', () => {
    const dispose = observeContentRegionLcp(null, CONTEXT);
    expect(() => dispose()).not.toThrow();
    expect(mockLogger.info).not.toHaveBeenCalled();
  });

  describe('with a PerformanceObserver that supports the entry type', () => {
    const original = globalThis.PerformanceObserver;
    let emit: ((entries: PerformanceEntry[]) => void) | undefined;
    let disconnected = false;

    beforeEach(() => {
      disconnected = false;
      class FakeObserver {
        static supportedEntryTypes = ['largest-contentful-paint'];
        constructor(private callback: (list: { getEntries: () => PerformanceEntry[] }) => void) {
          emit = (entries) => this.callback({ getEntries: () => entries });
        }
        observe() {}
        disconnect() {
          disconnected = true;
        }
        takeRecords() {
          return [];
        }
      }
      globalThis.PerformanceObserver = FakeObserver as unknown as typeof PerformanceObserver;
    });

    afterEach(() => {
      globalThis.PerformanceObserver = original;
      emit = undefined;
    });

    it('reports an LCP entry whose element is inside the content region', () => {
      const container = document.createElement('div');
      const img = document.createElement('img');
      container.appendChild(img);
      document.body.appendChild(container);

      const dispose = observeContentRegionLcp(container, CONTEXT);
      emit?.([{ startTime: 812.5, element: img } as unknown as PerformanceEntry]);

      const call = mockLogger.info.mock.calls.find(([msg]) =>
        String(msg).includes('content-region LCP')
      );
      expect(payloadOf(call)).toMatchObject({ ms: 812.5, elementTag: 'img', ...CONTEXT });
      dispose();
      expect(disconnected).toBe(true);
    });

    it('ignores an LCP entry painted outside the content region (page-global LCP)', () => {
      const container = document.createElement('div');
      const outside = document.createElement('img');
      document.body.append(container, outside);

      observeContentRegionLcp(container, CONTEXT);
      emit?.([{ startTime: 400, element: outside } as unknown as PerformanceEntry]);

      expect(
        mockLogger.info.mock.calls.some(([msg]) => String(msg).includes('content-region LCP'))
      ).toBe(false);
    });

    it('ignores an entry with no element rather than attributing it on a guess', () => {
      const container = document.createElement('div');
      document.body.appendChild(container);

      observeContentRegionLcp(container, CONTEXT);
      emit?.([{ startTime: 400, element: null } as unknown as PerformanceEntry]);

      expect(
        mockLogger.info.mock.calls.some(([msg]) => String(msg).includes('content-region LCP'))
      ).toBe(false);
    });
  });
});

describe('missing-API degradation', () => {
  const originalPerformance = globalThis.performance;

  afterEach(() => {
    Object.defineProperty(globalThis, 'performance', {
      value: originalPerformance,
      writable: true,
      configurable: true,
    });
  });

  /** An environment with no User Timing API at all must still emit, not throw. */
  it('still emits region and section signals with no performance API', () => {
    Object.defineProperty(globalThis, 'performance', {
      value: undefined,
      writable: true,
      configurable: true,
    });

    expect(() => {
      markRegionStart('content-region', CONTEXT);
      markRegionComplete('content-region', CONTEXT);
      markSectionStart('sec-1', CONTEXT);
      markSectionComplete('sec-1', 'metadata-table', CONTEXT);
      trackJumpChip('group-1');
      trackPivotNavigation({ fromEntityId: 'a', toEntityId: 'b', via: 'relationship-row' });
    }).not.toThrow();

    const region = mockLogger.info.mock.calls.find(([msg]) =>
      String(msg).includes('region render complete')
    );
    expect(payloadOf(region).ms).toBeNull();
  });

  it('survives a performance object whose mark/measure throw', () => {
    Object.defineProperty(globalThis, 'performance', {
      value: {
        mark: () => {
          throw new Error('buffer full');
        },
        measure: () => {
          throw new Error('buffer full');
        },
        now: () => {
          throw new Error('nope');
        },
      },
      writable: true,
      configurable: true,
    });

    expect(() => {
      markSectionStart('sec-1', CONTEXT);
      markSectionComplete('sec-1', 'timeline', CONTEXT);
      trackJumpChip('group-1');
    }).not.toThrow();
    expect(mockLogger.info).toHaveBeenCalled();
  });
});
