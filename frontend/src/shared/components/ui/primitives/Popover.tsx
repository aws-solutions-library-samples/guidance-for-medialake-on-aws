/**
 * Popover — standalone RAC Popover + DialogTrigger wrapper.
 *
 * Renders an arbitrary trigger element (e.g. a Button) and a floating panel
 * with the project's dropdown surface styling. Use this for filter panels,
 * column managers, and any non-menu overlay content.
 */

import type { ReactNode } from 'react';
import {
  Dialog,
  DialogTrigger,
  Popover as RACPopover,
  type PopoverProps as RACPopoverProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { surfaceClasses } from '@/config/surface';

// Types

export interface PopoverProps {
  /** The trigger element (e.g. a Button). */
  trigger: ReactNode;
  /**
   * Panel content. A render function receives RAC Dialog's `close` so
   * editors can commit-and-dismiss programmatically.
   */
  children: ReactNode | ((opts: { close: () => void }) => ReactNode);
  /** Popover placement relative to the trigger. */
  placement?: RACPopoverProps['placement'];
  /** Additional className applied to the popover container. */
  className?: string;
  /** Accessible name for the popover dialog. */
  'aria-label'?: string;
  /**
   * Called when the popover opens or closes.
   *
   * Forwarded to RAC's `DialogTrigger`, which owns the open state — this is a
   * notification, not control. Useful for work that should happen at the moment a panel
   * is revealed (refreshing whatever it is about to display) rather than on mount.
   */
  onOpenChange?: (isOpen: boolean) => void;
}

// Popover

export function Popover({
  trigger,
  children,
  placement = 'bottom start',
  className,
  'aria-label': ariaLabel,
  onOpenChange,
}: PopoverProps) {
  return (
    <DialogTrigger onOpenChange={onOpenChange}>
      {trigger}
      <RACPopover
        placement={placement}
        className={clsx(
          surfaceClasses('dropdown'),
          'p-1 outline-none',
          // z-50 matches Dialog/Tooltip — without it the portal sat at
          // z:auto and fixed positive-z chrome (TopBar) painted above it.
          'z-50',
          // Enter/exit animation, consistent with Menu/Select/ComboBox.
          'entering:animate-in entering:fade-in entering:zoom-in-95',
          'exiting:animate-out exiting:fade-out exiting:zoom-out-95',
          className
        )}
      >
        <Dialog className="outline-none" aria-label={ariaLabel}>
          {typeof children === 'function' ? ({ close }) => children({ close }) : children}
        </Dialog>
      </RACPopover>
    </DialogTrigger>
  );
}
