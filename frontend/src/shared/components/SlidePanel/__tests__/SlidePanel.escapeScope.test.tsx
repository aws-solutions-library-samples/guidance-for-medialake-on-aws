/** SlidePanel `escapeScope`: panel-scoped Escape for panels read alongside the page. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';

const keyboard = vi.hoisted(() => ({ enabled: undefined as boolean | undefined }));

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 380, isResizing: false, resizeHandleProps: {} }),
}));
vi.mock('@/hooks/useKeyboard', () => ({
  useKeyboard: (options: { enabled?: boolean }) => {
    keyboard.enabled = options.enabled;
  },
}));

import { SlidePanel } from '../SlidePanel';

const panel = (onClose: () => void, escapeScope?: 'document' | 'panel') => (
  <SlidePanel isOpen onClose={onClose} title="Panel" escapeScope={escapeScope}>
    <button type="button">inside</button>
  </SlidePanel>
);

describe('SlidePanel escapeScope', () => {
  afterEach(cleanup);

  it('defaults to the document-wide Escape listener', () => {
    render(panel(vi.fn()));
    expect(keyboard.enabled).toBe(true);
  });

  it('panel scope turns the document listener off', () => {
    render(panel(vi.fn(), 'panel'));
    expect(keyboard.enabled).toBe(false);
  });

  it('panel scope closes on Escape inside the panel only', () => {
    const onClose = vi.fn();
    render(panel(onClose, 'panel'));
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(screen.getByText('inside'), { key: 'Escape' });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('panel scope ignores other keys and Escape an inner control handled', () => {
    const onClose = vi.fn();
    render(panel(onClose, 'panel'));
    fireEvent.keyDown(screen.getByText('inside'), { key: 'Enter' });
    const inside = screen.getByText('inside');
    inside.addEventListener('keydown', (e) => e.preventDefault());
    fireEvent.keyDown(inside, { key: 'Escape' });
    expect(onClose).not.toHaveBeenCalled();
  });
});
