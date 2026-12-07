/**
 * TranscriptTab — Component Tests
 *
 * Verifies transcript rendering, click-to-seek wiring, and the empty state.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { TranscriptTab } from '../TranscriptTab';
import type { AIMetadata } from '../../../../types';

afterEach(() => {
  cleanup();
});

describe('TranscriptTab', () => {
  it('renders the transcript section with segment text', () => {
    const aiMetadata: AIMetadata = {
      status: 'complete',
      transcript: [
        { start: 5, end: 8, text: 'First line', confidence: 0.9 },
        { start: 12, end: 15, text: 'Second line', confidence: 0.9 },
      ],
    };

    render(<TranscriptTab aiMetadata={aiMetadata} />);

    expect(screen.getByText('DETAIL.TRANSCRIPT')).toBeInTheDocument();
    expect(screen.getByText('First line')).toBeInTheDocument();
    expect(screen.getByText('Second line')).toBeInTheDocument();
  });

  it('calls onSeek with the segment start time when a timestamp is clicked', async () => {
    const user = userEvent.setup();
    const onSeek = vi.fn();
    const aiMetadata: AIMetadata = {
      status: 'complete',
      transcript: [{ start: 42, end: 50, text: 'Seek me', confidence: 0.9 }],
    };

    render(<TranscriptTab aiMetadata={aiMetadata} onSeek={onSeek} />);

    // The timestamp button is the seek control
    await user.click(screen.getByRole('button', { name: /Seek to/i }));
    expect(onSeek).toHaveBeenCalledWith(42);
  });

  it('renders an empty state when there is no transcript', () => {
    render(<TranscriptTab aiMetadata={{ status: 'complete' }} />);
    expect(screen.getByText('AI.NO_TRANSCRIPT')).toBeInTheDocument();
  });

  it('renders an empty state when the transcript array is empty', () => {
    render(<TranscriptTab aiMetadata={{ status: 'complete', transcript: [] }} />);
    expect(screen.getByText('AI.NO_TRANSCRIPT')).toBeInTheDocument();
  });
});
