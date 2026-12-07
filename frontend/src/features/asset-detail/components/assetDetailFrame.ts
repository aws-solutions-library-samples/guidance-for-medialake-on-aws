import { clsx } from 'clsx';

/**
 * The page frame: the viewport below the top bar, less the assistant box when the
 * panels are stacked.
 *
 * The frame fills the viewport and the panels scroll inside it, so the shell's spacer at
 * the end of `<main>` cannot clear the floating assistant box (`AgentPromptDock`): at
 * tablet widths the stacked Files panel ran under it and its last rows could not be
 * reached. With the panels side by side the box sits over the media stage instead, so
 * the frame only gives up the box's height (the spacer's `h-24`) when the panels are
 * stacked. Below `sm` the box is hidden, and so is the reservation.
 */
export function assetDetailFrameClass({
  fillPanels,
  dockVisible,
}: {
  fillPanels: boolean;
  dockVisible: boolean;
}): string {
  return clsx(
    'h-[calc(100vh-5rem-2rem)] overflow-hidden',
    fillPanels && dockVisible && 'sm:h-[calc(100vh-5rem-2rem-6rem)]'
  );
}
