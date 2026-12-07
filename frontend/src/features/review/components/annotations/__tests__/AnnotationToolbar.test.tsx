/**
 * AnnotationToolbar tests.
 *
 * Tools are gated by viewer capabilities (no type-branching), and the active
 * segment label surfaces so the reviewer knows new annotations default to it.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AnnotationToolbar } from '../AnnotationToolbar';
import type { ViewerCapabilities } from '../../viewers/types';

const imageCaps: ViewerCapabilities = {
  timeline: false,
  zoomPan: true,
  pages: false,
  frameStepping: false,
  regionDrawing: true,
  textSelection: false,
  anchorKinds: ['REGION'],
};

const videoCaps: ViewerCapabilities = {
  timeline: true,
  zoomPan: false,
  pages: false,
  frameStepping: true,
  regionDrawing: true,
  textSelection: false,
  anchorKinds: ['TIME_RANGE'],
};

describe('AnnotationToolbar (capability-driven)', () => {
  it('shows region tools for an image viewer, hides timeline tools', () => {
    render(
      <AnnotationToolbar
        capabilities={imageCaps}
        activeTool={null}
        color="#f43f5e"
        onToolChange={vi.fn()}
        onColorChange={vi.fn()}
      />
    );
    expect(screen.getByRole('button', { name: 'Rectangle' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Pin' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Timecode comment' })).toBeNull();
  });

  it('shows timeline tools for a video viewer', () => {
    render(
      <AnnotationToolbar
        capabilities={videoCaps}
        activeTool={null}
        color="#f43f5e"
        onToolChange={vi.fn()}
        onColorChange={vi.fn()}
      />
    );
    expect(screen.getByRole('button', { name: 'Timecode comment' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Mark in-point' })).toBeInTheDocument();
  });

  it('surfaces the active-segment target label', () => {
    render(
      <AnnotationToolbar
        capabilities={videoCaps}
        activeTool={null}
        color="#f43f5e"
        activeSegmentLabel="Act two"
        onToolChange={vi.fn()}
        onColorChange={vi.fn()}
      />
    );
    expect(screen.getByText(/Act two/)).toBeInTheDocument();
  });

  it('arms a tool on selection', async () => {
    const onToolChange = vi.fn();
    render(
      <AnnotationToolbar
        capabilities={imageCaps}
        activeTool={null}
        color="#f43f5e"
        onToolChange={onToolChange}
        onColorChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'Rectangle' }));
    expect(onToolChange).toHaveBeenCalledWith('rect');
  });
});

describe('AnnotationToolbar — disabled for this caller', () => {
  it('disables every tool and explains why once', () => {
    render(
      <AnnotationToolbar
        capabilities={imageCaps}
        activeTool={null}
        color="#f43f5e"
        disabled
        disabledReason="Only assigned reviewers can do this."
        onToolChange={vi.fn()}
        onColorChange={vi.fn()}
      />
    );
    expect(screen.getByRole('button', { name: 'Pin' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Rectangle' })).toBeDisabled();
    expect(screen.getByTestId('annotate-reason')).toHaveTextContent(
      'Only assigned reviewers can do this.'
    );
    expect(
      screen.getAllByRole('group', { name: 'Only assigned reviewers can do this.' })
    ).toHaveLength(1);
  });
});
