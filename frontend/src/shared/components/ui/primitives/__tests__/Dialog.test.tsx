/**
 * Unit tests for Dialog RAC wrapper.
 *
 * Validates rendering, size classes, placement (center/drawer),
 * dismiss behavior, and surface styling.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Dialog } from '../Dialog';

describe('Dialog', () => {
  it('renders children when open', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Dialog content</p>
      </Dialog>
    );
    expect(screen.getByText('Dialog content')).toBeDefined();
  });

  it('does not render children when closed', () => {
    render(
      <Dialog isOpen={false} onClose={vi.fn()}>
        <p>Hidden content</p>
      </Dialog>
    );
    expect(screen.queryByText('Hidden content')).toBeNull();
  });

  // React Aria focuses the dialog element itself on open; without a focus-visible style
  // that focus was invisible (outline: none, transparent box-shadow).
  it('gives the dialog element a visible keyboard focus ring', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Content</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('focus-visible:ring-2');
    expect(dialog.className).toContain(
      'focus-visible:ring-[var(--color-focus-ring,var(--color-primary))]'
    );
  });

  it('renders with role="dialog"', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Content</p>
      </Dialog>
    );
    expect(screen.getByRole('dialog')).toBeDefined();
  });

  it('applies modal surface classes to the dialog element', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Styled</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    // surfaceClasses('modal') includes elevated backdrop blur
    expect(dialog.className).toContain('surface-elevated-backdrop');
    expect(dialog.className).toContain('bg-[var(--surface-elevated-bg)]');
  });

  // Padding is overridable
  //
  // This box owns `p-6`. Composed with `clsx`, a caller's `p-0`/`p-4` survived
  // alongside it and the winner was decided by stylesheet order, so callers
  // that meant to opt out silently got the primitive's padding PLUS their own.
  // `cn` (tailwind-merge) makes the caller last-one-wins.

  it("lets a caller's p-0 override the default instead of doubling it", () => {
    render(
      <Dialog isOpen onClose={vi.fn()} className="p-0">
        <p>No padding</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('p-0');
    expect(dialog.className).not.toContain('p-6');
  });

  it('resolves a non-zero padding override to a single padding class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} className="p-4">
        <p>Tighter padding</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('p-4');
    expect(dialog.className).not.toContain('p-6');
  });

  it('applies default md size class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Default size</p>
      </Dialog>
    );
    // The Modal wrapper gets the size class; find it via the dialog's parent
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    // Clamped to the viewport so the box cannot be wider than a phone screen.
    expect(modal?.className).toContain('max-w-[min(28rem,calc(100vw-2rem))]');
  });

  it('applies sm size class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="sm">
        <p>Small</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    // Clamped to the viewport so the box cannot be wider than a phone screen.
    expect(modal?.className).toContain('max-w-[min(24rem,calc(100vw-2rem))]');
  });

  it('applies the panel size: 40rem wide, a fixed height, and a dialog box that does not scroll', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="panel" aria-label="Node settings">
        <p>Panel</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    expect(modal?.className).toContain('w-[min(40rem,calc(100vw-2rem))]');
    expect(modal?.className).toContain('h-[min(56rem,calc(100vh-2rem))]');
    // The panel lays out its own scrolling body, so the box fills the frame and never scrolls.
    expect(dialog.className).toContain('h-full');
    expect(dialog.className).not.toContain('overflow-y-auto');
  });

  it('applies lg size class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="lg">
        <p>Large</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    // Clamped to the viewport so the box cannot be wider than a phone screen.
    expect(modal?.className).toContain('max-w-[min(32rem,calc(100vw-2rem))]');
  });

  it('applies xl size class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="xl">
        <p>XL</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    // Clamped to the viewport so the box cannot be wider than a phone screen.
    expect(modal?.className).toContain('max-w-[min(36rem,calc(100vw-2rem))]');
  });

  it('applies full size class', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="full">
        <p>Full</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    // size=full fills the viewport (see a35bb46): 95vw × 92vh on the modal
    expect(modal?.className).toContain('w-[95vw]');
    expect(modal?.className).toContain('h-[92vh]');
  });

  it('applies center placement by default', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Centered</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    expect(modal?.className).toContain('mx-auto');
    expect(modal?.className).toContain('my-auto');
  });

  it('applies left drawer placement classes', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} placement="left">
        <p>Left drawer</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    expect(modal?.className).toContain('fixed');
    expect(modal?.className).toContain('inset-y-0');
    expect(modal?.className).toContain('left-0');
    // Drawer dialog should have no rounded corners
    expect(dialog.className).toContain('rounded-none');
    expect(dialog.className).toContain('h-full');
  });

  it('applies right drawer placement classes', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} placement="right">
        <p>Right drawer</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    const modal = dialog.parentElement;
    expect(modal?.className).toContain('fixed');
    expect(modal?.className).toContain('inset-y-0');
    expect(modal?.className).toContain('right-0');
    expect(dialog.className).toContain('rounded-none');
    expect(dialog.className).toContain('h-full');
  });

  // A centered dialog has nothing outside it to scroll, so if it is allowed to
  // grow past the viewport its overflow — typically the footer actions — becomes
  // unreachable. It must be bounded AND scrollable.
  it('bounds a centered dialog to the viewport and scrolls its overflow', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="lg">
        <p>Tall content</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('overflow-y-auto');
    // `min-h-0` lets the dialog shrink below its content height. Without it a
    // flex item's default `min-height:auto` keeps it at full content height and
    // the clamp silently does nothing.
    expect(dialog.className).toContain('min-h-0');
    // The clamp lives on the Modal wrapper, and `flex flex-col` is what makes it
    // apply to the dialog: a percentage max-height would resolve against this
    // parent's SPECIFIED height (`auto`) and compute to `none`. Verified in a
    // real browser — 24 rows at a 700px viewport render a 668px scrollable
    // dialog whose footer is reachable; without the flex column the same dialog
    // rendered 1718px tall with the footer off-screen.
    const modal = dialog.parentElement;
    expect(modal?.className).toContain('max-h-full');
    expect(modal?.className).toContain('flex');
    expect(modal?.className).toContain('flex-col');
  });

  it('insets the overlay so a viewport-height dialog is not flush to the edges', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Inset</p>
      </Dialog>
    );
    const overlay = screen.getByRole('dialog').parentElement?.parentElement;
    expect(overlay?.className).toContain('p-4');
  });

  // size='full' consumers lay out their own h-full flex column with an internal
  // scroll region; scrolling the dialog too would nest a second scrollbar.
  it('does not scroll a full-size dialog, which manages its own layout', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} size="full">
        <p>Full</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('h-full');
    expect(dialog.className).not.toContain('overflow-y-auto');
  });

  it('merges custom className onto the dialog element', () => {
    render(
      <Dialog isOpen onClose={vi.fn()} className="custom-dialog">
        <p>Custom</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('custom-dialog');
  });

  it('includes padding on the dialog element', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Padded</p>
      </Dialog>
    );
    const dialog = screen.getByRole('dialog');
    expect(dialog.className).toContain('p-6');
  });

  it('calls onClose when Escape is pressed', async () => {
    const onClose = vi.fn();
    const user = userEvent.setup();
    render(
      <Dialog isOpen onClose={onClose}>
        <p>Escapable</p>
      </Dialog>
    );
    await user.keyboard('{Escape}');
    expect(onClose).toHaveBeenCalledOnce();
  });

  it('renders backdrop overlay with bg-overlay-backdrop', () => {
    render(
      <Dialog isOpen onClose={vi.fn()}>
        <p>Backdrop</p>
      </Dialog>
    );
    // The ModalOverlay renders as a fixed overlay element
    const dialog = screen.getByRole('dialog');
    // Walk up to find the overlay (grandparent of the dialog)
    const modal = dialog.parentElement;
    const overlay = modal?.parentElement;
    expect(overlay).toBeDefined();
    expect(overlay?.className).toContain('bg-overlay-backdrop');
    expect(overlay?.className).toContain('fixed');
    expect(overlay?.className).toContain('inset-0');
  });
});
