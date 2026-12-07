import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { PanelCollectionRow } from '../PanelCollectionRow';

type TestFrameCallback = (time: number) => void;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete (Element.prototype as unknown as Record<string, unknown>).scrollIntoView;
});

describe('PanelCollectionRow', () => {
  it('uses one selected and active visual contract with stable inset padding', () => {
    const { rerender } = render(
      <PanelCollectionRow isSelected data-testid="row">
        Row
      </PanelCollectionRow>
    );
    const row = screen.getByTestId('row');
    expect(row).toHaveClass('px-1', 'bg-primary/20', 'ring-primary');
    expect(row).toHaveAttribute('aria-current', 'true');

    rerender(
      <PanelCollectionRow isActive data-testid="row">
        Row
      </PanelCollectionRow>
    );
    expect(row).toHaveClass('bg-primary/10', 'ring-primary/40');
    expect(row).not.toHaveAttribute('aria-current');
  });

  it('activates the row background without stealing nested controls', async () => {
    const onAction = vi.fn();
    const onButton = vi.fn();
    render(
      <PanelCollectionRow onAction={onAction} data-testid="row">
        <span>Selectable text</span>
        <button type="button" onClick={onButton}>
          Open
        </button>
      </PanelCollectionRow>
    );

    await userEvent.click(screen.getByTestId('row'));
    expect(onAction).toHaveBeenCalledOnce();

    await userEvent.click(screen.getByRole('button', { name: 'Open' }));
    expect(onButton).toHaveBeenCalledOnce();
    expect(onAction).toHaveBeenCalledOnce();
  });

  it('preserves a text selection inside the row', async () => {
    const onAction = vi.fn();
    render(
      <PanelCollectionRow onAction={onAction} data-testid="row">
        <span>Selectable text</span>
      </PanelCollectionRow>
    );
    const text = screen.getByText('Selectable text');
    vi.spyOn(window, 'getSelection').mockReturnValue({
      isCollapsed: false,
      rangeCount: 1,
      anchorNode: text.firstChild,
      focusNode: text.firstChild,
    } as unknown as Selection);

    await userEvent.click(text);
    expect(onAction).not.toHaveBeenCalled();
  });

  it('restores its viewport position after an action changes content above it', async () => {
    let top = 120;
    const frames: TestFrameCallback[] = [];
    vi.stubGlobal('requestAnimationFrame', (callback: TestFrameCallback) => {
      frames.push(callback);
      return 1;
    });
    const onAction = vi.fn(() => {
      top = 220;
    });
    render(
      <div data-panel-scroll-container data-testid="scroller">
        <PanelCollectionRow onAction={onAction} data-testid="row">
          Row
        </PanelCollectionRow>
      </div>
    );
    const scroller = screen.getByTestId('scroller');
    const row = screen.getByTestId('row');
    scroller.scrollTop = 10;
    row.getBoundingClientRect = () => ({ top }) as DOMRect;

    await userEvent.click(row);
    expect(onAction).toHaveBeenCalledOnce();
    expect(frames).toHaveLength(1);
    frames[0]!(0);
    expect(scroller.scrollTop).toBe(110);
  });

  it('reveals only an explicitly external selected row', () => {
    const reveal = vi.fn();
    Object.defineProperty(Element.prototype, 'scrollIntoView', {
      configurable: true,
      value: reveal,
    });
    const { rerender } = render(
      <PanelCollectionRow isSelected revealOnSelected={false} data-testid="row">
        Row
      </PanelCollectionRow>
    );
    expect(reveal).not.toHaveBeenCalled();

    rerender(
      <PanelCollectionRow isSelected revealOnSelected data-testid="row">
        Row
      </PanelCollectionRow>
    );
    expect(reveal).toHaveBeenCalledOnce();
    expect(reveal).toHaveBeenCalledWith({ block: 'nearest' });
  });
});
