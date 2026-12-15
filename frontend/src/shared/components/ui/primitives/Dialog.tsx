/**
 * Dialog — RAC wrapper for modal dialogs and drawer panels.
 *
 * Uses React Aria Components' ModalOverlay + Modal + Dialog for
 * accessible modal dialogs and drawer panels. Placement prop controls
 * whether the dialog appears centered (modal) or slides from a side (drawer).
 *
 * RAC handles focus trapping, Escape-to-close, and ARIA attributes automatically.
 */

import { ModalOverlay, Modal, Dialog as RACDialog } from 'react-aria-components';
import { clsx } from 'clsx';
import type { ReactNode } from 'react';
import { surfaceClasses } from '@/config/surface';
import { cn } from '@/shared/utils/cn';

// Types

export type DialogSize = 'sm' | 'md' | 'lg' | 'xl' | '2xl' | 'wide' | 'full' | 'panel';
export type DialogPlacement = 'center' | 'left' | 'right';

export interface DialogProps {
  isOpen: boolean;
  onClose: () => void;
  children: ReactNode;
  size?: DialogSize;
  placement?: DialogPlacement;
  className?: string;
  /**
   * Accessible name for the dialog. Required for a11y unless the children
   * include a `<Heading slot="title">`. RAC warns otherwise.
   */
  'aria-label'?: string;
  'aria-labelledby'?: string;
}

// Class maps

// Each centred size is its DESIGN width or the viewport minus a 1rem gutter each side,
// whichever is smaller. A bare `max-w-lg` is 32rem, which is wider than a 390px phone:
// the box overflowed the viewport and, because a centred dialog is clipped rather than
// scrolled sideways, both edges were cut off — the Save button read "Sa" and every field
// name lost its right-hand side. Expressed as one arbitrary value per size because two
// competing `max-w-*` classes would just let the last one win.
const sizeClasses: Record<DialogSize, string> = {
  sm: 'max-w-[min(24rem,calc(100vw-2rem))]',
  md: 'max-w-[min(28rem,calc(100vw-2rem))]',
  lg: 'max-w-[min(32rem,calc(100vw-2rem))]',
  xl: 'max-w-[min(36rem,calc(100vw-2rem))]',
  // Two-column content (card grids) — wide enough for two readable columns.
  '2xl': 'max-w-[min(64rem,calc(100vw-2rem))]',
  // A detail drawer with a tab row (the run panel): wide enough that seven step
  // tabs sit on one line, where `xl` wrapped them to three.
  wide: 'max-w-[min(56rem,calc(100vw-2rem))]',
  full: 'w-[95vw] h-[92vh]',
  // The node settings panel: 40rem wide and a FIXED height, so the frame does not
  // jump as its tabs change length. Like `full`, the content lays out its own
  // header, scrolling body and footer, so the dialog box itself must not scroll.
  panel: 'w-[min(40rem,calc(100vw-2rem))] h-[min(56rem,calc(100vh-2rem))]',
};

/** Sizes whose content owns its scroll region: the dialog box fills them and never scrolls. */
const SELF_SCROLLING_SIZES: ReadonlySet<DialogSize> = new Set(['full', 'panel']);

// Dialog

export function Dialog({
  isOpen,
  onClose,
  children,
  size = 'md',
  placement = 'center',
  className,
  'aria-label': ariaLabel,
  'aria-labelledby': ariaLabelledBy,
}: DialogProps) {
  const isDrawer = placement === 'left' || placement === 'right';

  return (
    <ModalOverlay
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      isDismissable
      className={({ isEntering, isExiting }) =>
        clsx(
          'fixed inset-0 z-50 bg-overlay-backdrop',
          'flex items-center justify-center',
          // Inset the centered modal from the viewport edges, so a dialog tall
          // enough to hit the clamp below stops short of them instead of sitting
          // flush. Drawers are `fixed`, so they position against the viewport
          // and are unaffected by it.
          'p-4',
          'transition-opacity duration-300',
          isEntering && 'animate-in fade-in',
          isExiting && 'animate-out fade-out',
          !isEntering && !isExiting && 'opacity-100'
        )
      }
    >
      <Modal
        className={({ isEntering, isExiting }) =>
          clsx(
            // Drawer placement
            isDrawer && 'fixed inset-y-0 h-full',
            isDrawer && placement === 'left' && 'left-0',
            isDrawer && placement === 'right' && 'right-0',
            // Center placement
            !isDrawer && 'mx-auto my-auto',
            // A centered modal may not grow past the viewport, or its overflow is
            // unreachable — there is nothing outside it to scroll.
            //
            // `flex flex-col` is load-bearing, not cosmetic. Clamping this box
            // alone does NOT bound the dialog inside it: a percentage `max-height`
            // resolves against the parent's SPECIFIED height, which is `auto`
            // here, so `max-h-full` on the dialog would compute to `none` and the
            // dialog would render full content height regardless. As a flex item
            // it instead shrinks to this clamped container (with `min-h-0` below
            // to permit shrinking past its content).
            !isDrawer && 'flex flex-col max-h-full',
            // Size
            sizeClasses[size],
            isDrawer && 'w-full',
            // Transitions
            'transition-transform duration-300',
            // Center enter/exit
            !isDrawer && isEntering && 'animate-in zoom-in-95 fade-in',
            !isDrawer && isExiting && 'animate-out zoom-out-95 fade-out',
            // Left drawer enter/exit
            placement === 'left' && isEntering && 'animate-in slide-in-from-left',
            placement === 'left' && isExiting && 'animate-out slide-out-to-left',
            // Right drawer enter/exit
            placement === 'right' && isEntering && 'animate-in slide-in-from-right',
            placement === 'right' && isExiting && 'animate-out slide-out-to-right'
          )
        }
      >
        <RACDialog
          aria-label={ariaLabel}
          aria-labelledby={ariaLabelledBy}
          // `cn` (tailwind-merge), NOT `clsx`: this box owns `p-6`, so a
          // consumer passing `p-0`/`p-4` needs last-one-wins conflict
          // resolution. Under `clsx` both classes survive and the winner is
          // decided by stylesheet order, which is why callers that meant to
          // opt out of the padding silently got `p-6` PLUS their own — the
          // double-padding defect. Every other class here is additive, so
          // routing them through `cn` changes nothing else.
          className={cn(
            surfaceClasses('modal'),
            'p-6 outline-none overscroll-contain',
            // React Aria moves focus to the dialog element itself on open (so the title
            // is announced). With only `outline-none` that focus was invisible to a
            // keyboard user — the active element showed no outline and a transparent
            // box-shadow. An inset ring on keyboard focus marks where focus is without
            // shifting layout; pointer-opened dialogs do not match `:focus-visible`.
            'focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--color-focus-ring,var(--color-primary))]',
            // Drawers are `h-full` inside a `fixed inset-y-0` modal, so content
            // taller than the viewport had nowhere to go and was simply clipped
            // (e.g. the execution-details drawer). Scroll it here so every
            // drawer consumer gets it; children that manage their own scroll
            // never overflow this box, so no double scrollbar appears.
            isDrawer && 'h-full rounded-none overflow-y-auto',
            // `size='full'` is a fixed 92vh box whose consumers lay out their own
            // `h-full flex-col` with an internal scroll region, so it must NOT
            // scroll here — that would nest a second scrollbar around theirs.
            !isDrawer && SELF_SCROLLING_SIZES.has(size) && 'h-full rounded-xl',
            // Centered dialogs grow with their content, so a tall one used to
            // overflow the viewport with its footer — the Save/Cancel buttons —
            // unreachable, because a centered box has nothing outside it to
            // scroll. Shrinking to the wrapper's clamp and scrolling here keeps
            // the whole dialog reachable at any viewport height.
            //
            // Consumers that manage their own scroll are unaffected: they never
            // exceed this box, so it stays non-scrolling and no double scrollbar
            // appears. Same reasoning as the drawer case above.
            //
            // `min-h-0` is required: a flex item's default `min-height:auto`
            // refuses to shrink below its content, which would defeat the clamp.
            !isDrawer && !SELF_SCROLLING_SIZES.has(size) && 'min-h-0 overflow-y-auto rounded-xl',
            className
          )}
        >
          {children}
        </RACDialog>
      </Modal>
    </ModalOverlay>
  );
}
