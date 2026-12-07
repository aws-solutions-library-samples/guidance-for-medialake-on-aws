/**
 * The asset page frame gives up the assistant box's height when its panels are stacked,
 * so the last rows of the stacked Files panel are not hidden under the box at tablet
 * widths (820 px). Side by side, the box sits over the media stage and
 * the frame keeps the full viewport.
 */
import { describe, expect, it } from 'vitest';
import { assetDetailFrameClass } from '../assetDetailFrame';

describe('assetDetailFrameClass', () => {
  it('reserves the box height from sm up when the panels are stacked and the box shows', () => {
    const cls = assetDetailFrameClass({ fillPanels: true, dockVisible: true });
    expect(cls).toContain('h-[calc(100vh-5rem-2rem)]');
    expect(cls).toContain('sm:h-[calc(100vh-5rem-2rem-6rem)]');
  });

  it('keeps the full viewport when the panels are side by side', () => {
    expect(assetDetailFrameClass({ fillPanels: false, dockVisible: true })).not.toContain('sm:h-');
  });

  it('keeps the full viewport when the box is hidden', () => {
    expect(assetDetailFrameClass({ fillPanels: true, dockVisible: false })).not.toContain('sm:h-');
  });
});
