/**
 * AiAnalysisTab — Component Tests
 *
 * Verifies AI analysis rendering (summary, sentiment, objects), that the
 * transcript is excluded (owned by the Transcript tab), and pending / failed
 * states.
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { AiAnalysisTab } from '../AiAnalysisTab';
import type { AIMetadata } from '../../../../types';

afterEach(() => {
  cleanup();
});

describe('AiAnalysisTab', () => {
  it('renders summary, sentiment and detected objects', () => {
    const aiMetadata: AIMetadata = {
      status: 'complete',
      summary: 'A short summary',
      sentiment: 'positive',
      objects: [{ label: 'car', confidence: 0.95, timestamps: [] }],
    };

    render(<AiAnalysisTab aiMetadata={aiMetadata} />);

    expect(screen.getByText('A short summary')).toBeInTheDocument();
    expect(screen.getByText('AI.SUMMARY')).toBeInTheDocument();
    expect(screen.getByText('AI.DETECTED_OBJECTS')).toBeInTheDocument();
    expect(screen.getByText('car')).toBeInTheDocument();
  });

  it('does NOT render the transcript (owned by the Transcript tab)', () => {
    const aiMetadata: AIMetadata = {
      status: 'complete',
      summary: 'Summary text',
      transcript: [{ start: 0, end: 2, text: 'UNIQUE_TRANSCRIPT_LINE', confidence: 0.9 }],
    };

    render(<AiAnalysisTab aiMetadata={aiMetadata} />);

    expect(screen.queryByText('UNIQUE_TRANSCRIPT_LINE')).not.toBeInTheDocument();
    expect(screen.queryByText('AI.TRANSCRIPT')).not.toBeInTheDocument();
  });

  it('renders the queued state when analysis is pending', () => {
    render(<AiAnalysisTab aiMetadata={{ status: 'pending' }} />);
    expect(screen.getByText('AI.QUEUED')).toBeInTheDocument();
  });

  it('renders the failed state when analysis failed', () => {
    render(<AiAnalysisTab aiMetadata={{ status: 'failed' }} />);
    expect(screen.getByText('AI.FAILED')).toBeInTheDocument();
  });
});
