import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { CropOverlay } from '../CropOverlay';
import { fitBox, parseRatio } from '../cropPlanModel';

const HD = { width: 1920, height: 1080 };
const ratio = parseRatio('9:16');

/**
 * The shared test setup's ResizeObserver never reports, so drive one that reports the
 * container at 960×540 — half the source size, a scale of 0.5.
 */
const realObserver = globalThis.ResizeObserver;
beforeEach(() => {
  globalThis.ResizeObserver = class {
    constructor(private readonly callback: (entries: unknown[], observer: unknown) => void) {}
    observe(target: Element) {
      this.callback(
        [{ target, contentRect: { width: 960, height: 540 } } as unknown as ResizeObserverEntry],
        this as unknown as ResizeObserver
      );
    }
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
});
afterEach(() => {
  globalThis.ResizeObserver = realObserver;
});

function setup(props: Partial<Parameters<typeof CropOverlay>[0]> = {}) {
  const onChange = vi.fn();
  const box = fitBox(HD, ratio);
  render(
    <CropOverlay box={box} source={HD} ratio={ratio} onChange={onChange} label="crop" {...props} />
  );
  return { onChange, box, el: screen.getByTestId('crop-box') };
}

describe('CropOverlay', () => {
  it('projects the source box onto the picture', () => {
    const { el, box } = setup();
    expect(el.style.left).toBe(`${box.x * 0.5}px`);
    expect(el.style.width).toBe(`${box.width * 0.5}px`);
    expect(el.getAttribute('aria-valuetext')).toContain(`${box.width} by ${box.height}`);
  });

  it('moves with the arrow keys, faster with Shift', () => {
    const { el, onChange, box } = setup();
    fireEvent.keyDown(el, { key: 'ArrowRight' });
    expect(onChange).toHaveBeenLastCalledWith({ ...box, x: box.x + 2 });
    fireEvent.keyDown(el, { key: 'ArrowLeft', shiftKey: true });
    expect(onChange).toHaveBeenLastCalledWith({ ...box, x: box.x - 20 });
  });

  it('resizes around the centre with [ and ], keeping the ratio', () => {
    const { el, onChange, box } = setup();
    fireEvent.keyDown(el, { key: '[' });
    const smaller = onChange.mock.lastCall?.[0];
    expect(smaller.width).toBeLessThan(box.width);
    expect(Math.abs(smaller.width / smaller.height - 9 / 16)).toBeLessThan(0.01);
  });

  it('drags the box in source pixels', () => {
    const { el, onChange, box } = setup();
    fireEvent.pointerDown(el, { button: 0, clientX: 100, clientY: 100, pointerId: 1 });
    fireEvent.pointerMove(screen.getByTestId('crop-overlay'), {
      clientX: 150,
      clientY: 100,
      pointerId: 1,
    });
    // 50 screen px at a 0.5 scale is 100 source px.
    expect(onChange).toHaveBeenLastCalledWith({ ...box, x: box.x + 100 });
  });

  it('is inert when read-only', () => {
    const { el, onChange } = setup({ readOnly: true });
    fireEvent.keyDown(el, { key: 'ArrowRight' });
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.queryByTestId('crop-handle-se')).toBeNull();
  });
});
