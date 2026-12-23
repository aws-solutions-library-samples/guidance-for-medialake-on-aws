/**
 * The edge cue on a horizontally scrolling row (the jump bar at phone width).
 *
 * The cue's presence logic is `scrollEdgesOf` + `edgeFadeStyle`: a side fades only when
 * content is hidden past it. The hook is checked against a row whose metrics are faked,
 * because jsdom does no layout.
 */

import { act, render, screen } from '@testing-library/react';
import { useRef } from 'react';
import { describe, expect, it } from 'vitest';

import { NO_SCROLL_EDGES, edgeFadeStyle, scrollEdgesOf, useScrollEdges } from '../scrollEdges';

describe('scrollEdgesOf', () => {
  it('shows no cue when the row fits', () => {
    expect(scrollEdgesOf({ scrollLeft: 0, scrollWidth: 300, clientWidth: 300 })).toEqual(
      NO_SCROLL_EDGES
    );
  });

  it('ignores a sub-pixel overflow', () => {
    expect(scrollEdgesOf({ scrollLeft: 0, scrollWidth: 300.5, clientWidth: 300 })).toEqual(
      NO_SCROLL_EDGES
    );
  });

  it('cues the end only, at the start of an overflowing row', () => {
    expect(scrollEdgesOf({ scrollLeft: 0, scrollWidth: 500, clientWidth: 300 })).toEqual({
      start: false,
      end: true,
    });
  });

  it('cues both sides in the middle', () => {
    expect(scrollEdgesOf({ scrollLeft: 80, scrollWidth: 500, clientWidth: 300 })).toEqual({
      start: true,
      end: true,
    });
  });

  it('cues the start only once scrolled to the end', () => {
    expect(scrollEdgesOf({ scrollLeft: 200, scrollWidth: 500, clientWidth: 300 })).toEqual({
      start: true,
      end: false,
    });
  });

  it('reads a right-to-left row (negative scrollLeft) the same way', () => {
    expect(scrollEdgesOf({ scrollLeft: -200, scrollWidth: 500, clientWidth: 300 })).toEqual({
      start: true,
      end: false,
    });
  });
});

describe('edgeFadeStyle', () => {
  it('has no mask without a cue', () => {
    expect(edgeFadeStyle(NO_SCROLL_EDGES)).toBeUndefined();
  });

  it('fades only the right side when only the end has more', () => {
    const style = edgeFadeStyle({ start: false, end: true });
    expect(style?.maskImage).toContain('transparent 100%');
    expect(style?.maskImage).not.toContain('transparent 0');
  });

  it('fades only the left side when only the start has more', () => {
    const style = edgeFadeStyle({ start: true, end: false });
    expect(style?.maskImage).toContain('transparent 0');
    expect(style?.maskImage).not.toContain('transparent 100%');
  });

  it('swaps the physical sides in a right-to-left page', () => {
    const style = edgeFadeStyle({ start: false, end: true }, true);
    expect(style?.maskImage).toContain('transparent 0');
    expect(style?.maskImage).not.toContain('transparent 100%');
  });

  it('carries no colour: only the alpha of a named black matters', () => {
    expect(edgeFadeStyle({ start: true, end: true })?.maskImage).not.toMatch(/#|rgb|hsl/);
  });
});

function Row() {
  const ref = useRef<HTMLDivElement>(null);
  const edges = useScrollEdges(ref);
  return (
    <div ref={ref} data-testid="row" data-start={edges.start} data-end={edges.end}>
      <span>chip</span>
    </div>
  );
}

describe('useScrollEdges', () => {
  it('measures on mount and again on scroll', () => {
    const metrics = { scrollLeft: 0, scrollWidth: 500, clientWidth: 300 };
    const proto = HTMLElement.prototype;
    const define = (name: keyof typeof metrics) =>
      Object.defineProperty(proto, name, { configurable: true, get: () => metrics[name] });
    define('scrollLeft');
    define('scrollWidth');
    define('clientWidth');
    try {
      render(<Row />);
      const row = screen.getByTestId('row');
      expect(row).toHaveAttribute('data-start', 'false');
      expect(row).toHaveAttribute('data-end', 'true');
      metrics.scrollLeft = 200;
      act(() => {
        row.dispatchEvent(new Event('scroll'));
      });
      expect(row).toHaveAttribute('data-start', 'true');
      expect(row).toHaveAttribute('data-end', 'false');
    } finally {
      for (const name of ['scrollLeft', 'scrollWidth', 'clientWidth']) {
        Reflect.deleteProperty(proto, name);
      }
    }
  });
});
