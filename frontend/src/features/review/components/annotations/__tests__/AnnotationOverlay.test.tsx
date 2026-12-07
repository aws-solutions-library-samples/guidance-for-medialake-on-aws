/**
 * AnnotationOverlay projection tests.
 *
 * The overlay renders committed region annotations from normalised geometry,
 * projected through the viewer's content rect. A change in the content rect
 * (resize / zoom) must re-project the SAME normalised region to new pixels — the
 * stored 0–1 geometry is never corrupted.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { AnnotationOverlay } from '../AnnotationOverlay';
import type { Annotation } from '../../../types/review';
import type { AssetViewerHandle, ContentRect } from '../../viewers/types';

function fakeViewer(rect: ContentRect): AssetViewerHandle {
  return {
    capabilities: {
      timeline: false,
      zoomPan: true,
      pages: false,
      frameStepping: false,
      regionDrawing: true,
      textSelection: false,
      anchorKinds: ['REGION'],
    },
    getContentRect: () => rect,
    toNormalized: (p) => ({
      x: (p.x - rect.left) / rect.width,
      y: (p.y - rect.top) / rect.height,
    }),
    fromNormalized: (p) => ({ x: rect.left + p.x * rect.width, y: rect.top + p.y * rect.height }),
    seekTo: vi.fn(),
    getFrameContext: () => null,
  };
}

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

describe('AnnotationOverlay projection', () => {
  it('projects a normalised region to pixel size against the content rect', () => {
    const viewer = fakeViewer({ left: 0, top: 0, width: 400, height: 200 });
    render(
      <AnnotationOverlay
        viewer={viewer}
        activeTool={null}
        color="#f43f5e"
        annotations={[annotation]}
      />
    );
    const marker = screen.getByRole('button', { name: 'Fix the logo' });
    // 0.5 × 400 = 200px wide, 0.5 × 200 = 100px tall.
    expect(marker.style.width).toBe('200px');
    expect(marker.style.height).toBe('100px');
  });

  it('re-projects the same region to new pixels at a larger content rect (resize-safe)', () => {
    const viewer = fakeViewer({ left: 0, top: 0, width: 800, height: 400 });
    render(
      <AnnotationOverlay
        viewer={viewer}
        activeTool={null}
        color="#f43f5e"
        annotations={[annotation]}
      />
    );
    const marker = screen.getByRole('button', { name: 'Fix the logo' });
    // Same normalised 0.5 → now 400px / 200px against the doubled rect.
    expect(marker.style.width).toBe('400px');
    expect(marker.style.height).toBe('200px');
    // Stored normalised geometry is untouched.
    expect(annotation.extent).toEqual({
      kind: 'region',
      box: { x: 0.25, y: 0.25, width: 0.5, height: 0.5 },
    });
  });

  it('is click-through (pointer-events none) when no tool is armed', () => {
    const viewer = fakeViewer({ left: 0, top: 0, width: 400, height: 200 });
    render(
      <AnnotationOverlay viewer={viewer} activeTool={null} color="#f43f5e" annotations={[]} />
    );
    const overlay = screen.getByTestId('annotation-overlay');
    expect(overlay.className).toContain('pointer-events-none');
  });

  it('captures pointer input (crosshair) when a tool is armed', () => {
    const viewer = fakeViewer({ left: 0, top: 0, width: 400, height: 200 });
    render(
      <AnnotationOverlay viewer={viewer} activeTool="rect" color="#f43f5e" annotations={[]} />
    );
    const overlay = screen.getByTestId('annotation-overlay');
    expect(overlay.className).toContain('cursor-crosshair');
  });
});
