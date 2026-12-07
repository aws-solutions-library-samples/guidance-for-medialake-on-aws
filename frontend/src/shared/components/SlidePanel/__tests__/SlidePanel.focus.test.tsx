/**
 * SlidePanel — keyboard focus.
 *
 * The notification center opened with focus left on the bell, Tab walked from the
 * panel into the page it covers (while the panel claimed `aria-modal`), and Escape
 * closed it with focus stranded on whatever page control Tab had reached. These
 * pin the contract: focus moves in on open, returns to the opener on close, a
 * panel drawn over the page closes when focus leaves it, and the panel does not
 * claim to be modal.
 */
import { useState } from 'react';
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 380, isResizing: false, resizeHandleProps: {} }),
}));

import { SlidePanel } from '../SlidePanel';

function Harness({
  closeOnFocusOut = false,
  bellLast = false,
}: {
  closeOnFocusOut?: boolean;
  /** Put the bell right before the panel in DOM order, so Shift+Tab reaches it. */
  bellLast?: boolean;
}) {
  const [isOpen, setIsOpen] = useState(false);
  const bellButton = (
    <button type="button" onClick={() => setIsOpen((open) => !open)}>
      Bell
    </button>
  );
  return (
    <>
      {!bellLast && bellButton}
      <button type="button">Page control</button>
      {bellLast && bellButton}
      <SlidePanel
        isOpen={isOpen}
        onClose={() => setIsOpen(false)}
        title="Notifications"
        closeOnFocusOut={closeOnFocusOut}
      >
        <button type="button">First item</button>
        <button type="button">Last item</button>
      </SlidePanel>
    </>
  );
}

const bell = () => screen.getByRole('button', { name: 'Bell' });

describe('SlidePanel focus', () => {
  afterEach(cleanup);

  it('moves focus into the panel when it opens', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(bell());
    expect(screen.getByRole('dialog', { name: 'Notifications' })).toHaveFocus();
  });

  it('opens from the keyboard with focus inside, and Tab reaches the first control', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    bell().focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('dialog')).toHaveFocus();
    await user.tab();
    // The header's close button comes first, then the body.
    expect(screen.getByRole('button', { name: 'ACCESSIBILITY.CLOSE_PANEL' })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole('button', { name: 'First item' })).toHaveFocus();
  });

  it('returns focus to the opener when Escape closes it', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    bell().focus();
    await user.keyboard('{Enter}');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(bell()).toHaveFocus();
  });

  it('returns focus to the opener when the close button closes it', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(bell());
    await user.click(screen.getByRole('button', { name: 'ACCESSIBILITY.CLOSE_PANEL' }));
    expect(bell()).toHaveFocus();
  });

  it('does not claim to be modal', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(bell());
    expect(screen.getByRole('dialog')).not.toHaveAttribute('aria-modal');
  });

  describe('closeOnFocusOut', () => {
    // Real Tab / Shift+Tab: jsdom leaves `relatedTarget` empty for a bare
    // `element.focus()`, and the behaviour under test is what the keyboard does.
    // DOM order is Bell, Page control, then the portalled panel, so Shift+Tab from
    // the panel's first control lands on the page control it would be covering.

    it('closes when Shift+Tab leaves the panel for a page control', async () => {
      const user = userEvent.setup();
      render(<Harness closeOnFocusOut />);
      await user.click(bell());
      await user.tab(); // close button, the panel's first control
      await user.tab({ shift: true });
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
      // Focus stays where the user moved it; it is not pulled back to the bell.
      expect(screen.getByRole('button', { name: 'Page control' })).toHaveFocus();
    });

    it('stays open while focus moves within the panel', async () => {
      const user = userEvent.setup();
      render(<Harness closeOnFocusOut />);
      await user.click(bell());
      await user.tab();
      await user.tab();
      await user.tab();
      expect(screen.getByRole('button', { name: 'Last item' })).toHaveFocus();
      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });

    it('stays open when focus moves to the opener, so its press can toggle it closed', async () => {
      const user = userEvent.setup();
      render(<Harness closeOnFocusOut bellLast />);
      await user.click(bell());
      await user.tab(); // close button
      await user.tab({ shift: true }); // back to the bell, the opener
      expect(bell()).toHaveFocus();
      expect(screen.getByRole('dialog')).toBeInTheDocument();
      await user.keyboard('{Enter}');
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    it('is off by default: a side panel stays open when focus moves to the page', async () => {
      const user = userEvent.setup();
      render(<Harness />);
      await user.click(bell());
      await user.tab();
      await user.tab({ shift: true });
      expect(screen.getByRole('button', { name: 'Page control' })).toHaveFocus();
      expect(screen.getByRole('dialog')).toBeInTheDocument();
    });
  });
});
