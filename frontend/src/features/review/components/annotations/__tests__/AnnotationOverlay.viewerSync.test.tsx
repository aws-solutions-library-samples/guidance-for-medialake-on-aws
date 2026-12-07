/**
 * AnnotationOverlay × ImageViewer — projection must track the viewer's own
 * content-rect changes, not just DOM layout events.
 *
 * Regression: the overlay re-projected only on window resize, scroll, and a
 * ResizeObserver on its own root. Image load (naturalWidth becomes known) and
 * zoom/pan (a CSS transform) fire none of those, so markers either never
 * appeared until an unrelated resize, or stayed pinned to the pre-zoom geometry
 * — detached from the pixels they annotate.
 */

import { describe, it, expect, vi, beforeAll, afterAll } from 'vitest';
import { fireEvent, render, screen, act } from '@testing-library/react';
import { useState, type ReactNode } from 'react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Button: ({
    children,
    onPress,
    isDisabled,
    ...rest
  }: {
    children: ReactNode;
    onPress?: () => void;
    isDisabled?: boolean;
    'aria-label'?: string;
  }) => (
    <button type="button" onClick={onPress} disabled={isDisabled} aria-label={rest['aria-label']}>
      {children}
    </button>
  ),
}));

import { AnnotationOverlay } from '../AnnotationOverlay';
import { ImageViewer } from '../../viewers/ImageViewer';
import type { Annotation } from '../../../types/review';
import type { AssetViewerHandle } from '../../viewers/types';

const annotation: Annotation = {
  annotationId: 'ann-1',
  reviewId: 'rev-1',
  tenantId: 't-1',
  commentType: 'REGION',
  author: { id: 'u1' },
  body: 'Fix the logo',
  status: 'OPEN',
  revisionCycle: 0,
  extent: { kind: 'region', box: { x: 0.25, y: 0.25, width: 0.5, height: 0.5 } },
};

// jsdom performs no layout: give every element a 400×200 box at the origin and
// the image a matching 400×200 intrinsic size, so the letterbox-contained base
// rect is exactly 400×200 and only zoom/pan changes it.
const originalRect = Element.prototype.getBoundingClientRect;
beforeAll(() => {
  Element.prototype.getBoundingClientRect = () =>
    ({ left: 0, top: 0, width: 400, height: 200, right: 400, bottom: 200, x: 0, y: 0 }) as DOMRect;
  Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', {
    configurable: true,
    get() {
      return this.dataset.loaded ? 400 : 0;
    },
  });
  Object.defineProperty(HTMLImageElement.prototype, 'naturalHeight', {
    configurable: true,
    get() {
      return this.dataset.loaded ? 200 : 0;
    },
  });
});
afterAll(() => {
  Element.prototype.getBoundingClientRect = originalRect;
  // @ts-expect-error restore jsdom's prototype getters
  delete HTMLImageElement.prototype.naturalWidth;
  // @ts-expect-error restore jsdom's prototype getters
  delete HTMLImageElement.prototype.naturalHeight;
});

function Workspace() {
  const [viewer, setViewer] = useState<AssetViewerHandle | null>(null);
  return (
    <div>
      <ImageViewer asset={{ assetId: 'a-1', url: '/media/a.png' }} handleRef={setViewer} />
      <AnnotationOverlay
        viewer={viewer}
        activeTool={null}
        color="#f43f5e"
        annotations={[annotation]}
      />
    </div>
  );
}

function loadImage() {
  const img = screen.getByRole('img');
  img.dataset.loaded = 'true';
  fireEvent.load(img);
}

describe('AnnotationOverlay re-projects on viewer content-rect changes', () => {
  it('renders markers once the image loads, without any resize/scroll event', () => {
    render(<Workspace />);
    expect(screen.queryByRole('button', { name: 'Fix the logo' })).toBeNull();

    act(() => loadImage());

    const marker = screen.getByRole('button', { name: 'Fix the logo' });
    expect(marker.style.width).toBe('200px');
    expect(marker.style.height).toBe('100px');
  });

  it('keeps markers attached to the image through zoom and reset', () => {
    render(<Workspace />);
    act(() => loadImage());

    fireEvent.click(screen.getByRole('button', { name: 'WORKSPACE.VIEWER.ZOOM_IN' }));
    let marker = screen.getByRole('button', { name: 'Fix the logo' });
    // Zoom 1.5×: the content rect is 600×300, centred → left = -100.
    expect(marker.style.width).toBe('300px');
    expect(marker.style.height).toBe('150px');
    // Region x = 0.25 → -100 + 0.25 × 600 = 50px.
    expect(marker.style.left).toBe('50px');

    fireEvent.click(screen.getByRole('button', { name: 'WORKSPACE.VIEWER.RESET_VIEW' }));
    marker = screen.getByRole('button', { name: 'Fix the logo' });
    expect(marker.style.width).toBe('200px');
    expect(marker.style.left).toBe('100px');
  });
});
