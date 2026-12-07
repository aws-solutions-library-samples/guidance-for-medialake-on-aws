/**
 * Toolbar — RAC wrapper with flex layout.
 *
 * Wraps RAC Toolbar for keyboard navigation between toolbar items.
 * RAC Toolbar provides Arrow key navigation between focusable children,
 * making it ideal for groups of buttons, toggles, or other controls.
 *
 * Classes compose through `cn` (clsx + tailwind-merge), not bare `clsx`. With
 * `clsx` a caller's `gap-*` was a SILENT no-op: both classes reached the element
 * and Tailwind's own scale ordering decided the winner, which is `gap-2` — so an
 * override looked applied and did nothing. Two call sites worked around it with an
 * inline `style={{ gap }}`, which is the only thing that outranks a class, and both
 * carried a comment explaining the workaround. `cn` makes the last class win, which
 * is what a caller passing one meant.
 */

// `react-aria-components` is imported DIRECTLY here, and that is the rule rather than
// an exception to it: this directory is the RAC boundary. The repo rule — "use RAC
// primitives, do not import react-aria-components directly" — is addressed at feature
// code, which must come through this barrel; 23 of the 33 files in this directory are
// the wrappers that make that possible.
import { Toolbar as RACToolbar, type ToolbarProps as RACToolbarProps } from 'react-aria-components';
import { cn } from '@/shared/utils/cn';

// Types

export type ToolbarProps = RACToolbarProps;

// Toolbar

export function Toolbar({ className, ...props }: ToolbarProps) {
  return <RACToolbar {...props} className={cn('flex items-center gap-2', className)} />;
}
