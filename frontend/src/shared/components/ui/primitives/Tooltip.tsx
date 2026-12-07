/**
 * Tooltip — RAC wrapper with theme-aware surface styling.
 *
 * Supports two usage patterns:
 *
 * 1. **Props API** (simple):
 *    ```tsx
 *    <Tooltip content="Help text">
 *      <Button>Hover me</Button>
 *    </Tooltip>
 *    ```
 *
 * 2. **Compound API** (for consumers using Tooltip.Trigger / Tooltip.Content):
 *    ```tsx
 *    <Tooltip>
 *      <Tooltip.Trigger>
 *        <Button>Hover me</Button>
 *      </Tooltip.Trigger>
 *      <Tooltip.Content>Help text</Tooltip.Content>
 *    </Tooltip>
 *    ```
 */

import {
  TooltipTrigger,
  Tooltip as RACTooltip,
  type TooltipProps as RACTooltipProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { Children, isValidElement, type ReactNode, type ReactElement } from 'react';
import { surfaceClasses } from '@/config/surface';

// Shared classes

const tooltipClasses = (isEntering: boolean, isExiting: boolean) =>
  clsx(
    surfaceClasses('tooltip'),
    'z-floating rounded-lg shadow-md',
    'text-[var(--color-text)]',
    'transition-opacity duration-200',
    isEntering && 'animate-in fade-in',
    isExiting && 'animate-out fade-out',
    !isEntering && !isExiting && 'opacity-100'
  );

// Sub-components for compound API

interface TooltipTriggerSubProps {
  children: ReactNode;
}

interface TooltipContentSubProps {
  children: ReactNode;
  placement?: RACTooltipProps['placement'];
}

/** Marker component — rendered by the parent Tooltip, not standalone. */
function TooltipTriggerSub({ children }: TooltipTriggerSubProps) {
  return <>{children}</>;
}
TooltipTriggerSub.displayName = 'Tooltip.Trigger';

/** Marker component — rendered by the parent Tooltip, not standalone. */
function TooltipContentSub({ children }: TooltipContentSubProps) {
  return <>{children}</>;
}
TooltipContentSub.displayName = 'Tooltip.Content';

// Types

export interface TooltipProps {
  /** Tooltip content — string or ReactNode (props API) */
  content?: ReactNode;
  /** Preferred placement relative to the trigger */
  placement?: RACTooltipProps['placement'];
  /** Delay in ms before showing the tooltip */
  delay?: number;
  /** Trigger element (props API) or Tooltip.Trigger + Tooltip.Content (compound API) */
  children: ReactNode;
}

// Helpers

function isCompoundChild(child: ReactElement, sub: { displayName?: string }): boolean {
  return (
    child.type === sub || (child.type as { displayName?: string })?.displayName === sub.displayName
  );
}

// Tooltip

function TooltipRoot({ content, placement = 'top', delay = 700, children }: TooltipProps) {
  // Detect compound usage: look for Tooltip.Trigger / Tooltip.Content children
  let triggerChild: ReactNode = null;
  let contentChild: ReactNode = null;
  let isCompound = false;

  Children.forEach(children, (child) => {
    if (isValidElement(child)) {
      if (isCompoundChild(child, TooltipTriggerSub)) {
        triggerChild = (child as ReactElement<TooltipTriggerSubProps>).props.children;
        isCompound = true;
      } else if (isCompoundChild(child, TooltipContentSub)) {
        contentChild = (child as ReactElement<TooltipContentSubProps>).props.children;
        // Check for placement override on Content
        const contentPlacement = (child as ReactElement<TooltipContentSubProps>).props.placement;
        if (contentPlacement) {
          placement = contentPlacement;
        }
        isCompound = true;
      }
    }
  });

  // Resolve trigger and tooltip content
  const resolvedTrigger = isCompound ? triggerChild : children;
  const resolvedContent = isCompound ? contentChild : content;

  return (
    <TooltipTrigger delay={delay}>
      {resolvedTrigger}
      <RACTooltip
        placement={placement}
        className={({ isEntering, isExiting }) => tooltipClasses(isEntering, isExiting)}
      >
        {resolvedContent}
      </RACTooltip>
    </TooltipTrigger>
  );
}

// Attach sub-components

export const Tooltip = Object.assign(TooltipRoot, {
  Trigger: TooltipTriggerSub,
  Content: TooltipContentSub,
});
