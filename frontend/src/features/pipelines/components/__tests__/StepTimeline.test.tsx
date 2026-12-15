/**
 * StepTimeline — Unit Tests.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Echo interpolation so we can assert on branch/count values.
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

import { StepTimeline } from '../StepTimeline';
import type { TimelineEntry } from '../../types';

function entry(over: Partial<TimelineEntry>): TimelineEntry {
  return {
    executionId: 'e1',
    stepName: 's1',
    attempt: 0,
    status: 'succeeded',
    attemptCount: 1,
    attempts: [],
    durationMs: 1000,
    ...over,
  };
}

describe('StepTimeline', () => {
  it('renders one row per step with node name', () => {
    render(
      <StepTimeline steps={[entry({ stepName: 'transcode' }), entry({ stepName: 'thumbnail' })]} />
    );
    expect(screen.getByText('transcode')).toBeInTheDocument();
    expect(screen.getByText('thumbnail')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem')).toHaveLength(2);
  });

  it('shows a Choice branch-taken chip', () => {
    render(<StepTimeline steps={[entry({ branchTaken: 'approved' })]} />);
    expect(
      screen.getByText(/PIPELINES\.EXECUTIONS\.DETAIL\.BRANCH_TAKEN.*approved/)
    ).toBeInTheDocument();
  });

  it('shows a Map item-count chip', () => {
    render(<StepTimeline steps={[entry({ itemCount: 12 })]} />);
    expect(screen.getByText(/PIPELINES\.EXECUTIONS\.DETAIL\.MAP_ITEMS.*12/)).toBeInTheDocument();
  });

  it('shows an attempts chip when retried', () => {
    render(<StepTimeline steps={[entry({ attemptCount: 3 })]} />);
    expect(screen.getByText(/PIPELINES\.EXECUTIONS\.DETAIL\.ATTEMPTS.*3/)).toBeInTheDocument();
  });

  it('marks the anchored step (failure-first hook)', () => {
    render(
      <StepTimeline
        steps={[entry({ stepName: 'ok' }), entry({ stepName: 'boom', status: 'failed' })]}
        anchorStepName="boom"
      />
    );
    const anchored = document.querySelector('[data-anchored="true"]');
    expect(anchored?.getAttribute('data-step')).toBe('boom');
  });

  it('renders the row body when provided (I/O accordion slot)', () => {
    render(
      <StepTimeline
        steps={[entry({ stepName: 's1' })]}
        renderRowBody={(s) => <div data-testid="body">{s.stepName}-io</div>}
      />
    );
    expect(screen.getByTestId('body')).toHaveTextContent('s1-io');
  });

  describe('wave containers (synthetic Parallel grouping)', () => {
    const WAVE_STEPS: TimelineEntry[] = [
      entry({ stepName: 'image_metadata' }),
      entry({
        stepName: 'Wave_1',
        isWave: true,
        waveMembers: ['image_proxy', 'write_descriptive_metadata'],
        durationMs: 970,
      }),
      entry({ stepName: 'image_proxy', parentWave: 'Wave_1', durationMs: 970 }),
      entry({ stepName: 'write_descriptive_metadata', parentWave: 'Wave_1', durationMs: 400 }),
      entry({ stepName: 'register_proxy' }),
    ];

    it('encapsulates member steps inside the wave container', () => {
      render(<StepTimeline steps={WAVE_STEPS} />);
      const container = screen.getByTestId('wave-container');
      // Name (localized "Wave 1") sits in the container header.
      expect(container).toHaveTextContent(/WAVE_LABEL.*"number":"1"/);
      expect(container).toHaveTextContent('PIPELINES.EXECUTIONS.DETAIL.WAVE_PARALLEL_HINT');
      // Both members render INSIDE the container, in waveMembers order.
      const memberNames = Array.from(container.querySelectorAll('[data-step]'))
        .map((el) => el.getAttribute('data-step'))
        .filter((n) => n !== 'Wave_1');
      expect(memberNames).toEqual(['image_proxy', 'write_descriptive_metadata']);
      // Members do NOT also render at the top level.
      const topLevel = screen
        .getAllByRole('listitem')
        .filter((el) => el.parentElement?.dataset.testid !== 'wave-container');
      expect(screen.getAllByText('image_proxy')).toHaveLength(1);
      expect(topLevel.length).toBeGreaterThan(0);
    });

    it('keeps members flat when the wave container row is missing (honest fallback)', () => {
      const noContainer = WAVE_STEPS.filter((s) => !s.isWave);
      render(<StepTimeline steps={noContainer} />);
      expect(screen.queryByTestId('wave-container')).toBeNull();
      expect(screen.getByText('image_proxy')).toBeInTheDocument();
      expect(screen.getByText('write_descriptive_metadata')).toBeInTheDocument();
    });

    it('falls back to the raw state name for non-standard wave names', () => {
      render(
        <StepTimeline
          steps={[
            entry({ stepName: 'Wave_1_2', isWave: true, waveMembers: [] }),
            entry({ stepName: 'CustomGroup', isWave: true, waveMembers: [] }),
          ]}
        />
      );
      // Wave_1_2 (collision-suffixed) still matches the wave pattern → number 1;
      // an arbitrary container name renders verbatim.
      expect(screen.getByText(/WAVE_LABEL.*"number":"1"/)).toBeInTheDocument();
      expect(screen.getByText('CustomGroup')).toBeInTheDocument();
    });

    it('anchors a failure inside a wave (windowing finds nested steps)', () => {
      render(
        <StepTimeline
          steps={[
            entry({
              stepName: 'Wave_1',
              isWave: true,
              waveMembers: ['boom'],
            }),
            entry({ stepName: 'boom', parentWave: 'Wave_1', status: 'failed' }),
          ]}
          anchorStepName="boom"
        />
      );
      const anchored = document.querySelector('[data-anchored="true"]');
      expect(anchored?.getAttribute('data-step')).toBe('boom');
    });
  });

  it('shows empty state when no steps', () => {
    render(<StepTimeline steps={[]} />);
    expect(screen.getByTestId('timeline-empty')).toBeInTheDocument();
  });

  describe('a very large run', () => {
    const many: TimelineEntry[] = Array.from({ length: 200 }, (_, i) =>
      entry({ stepName: `s${i}` })
    );

    it('renders a page around the anchor (stays bounded)', () => {
      render(<StepTimeline steps={many} anchorStepName="s150" />);
      // Paged — not all 200 rendered.
      expect(screen.getAllByRole('listitem').length).toBeLessThanOrEqual(60);
      // The anchor is within the page.
      expect(document.querySelector('[data-step="s150"]')).toBeTruthy();
    });

    it('says it is showing part of the run instead of stopping silently', () => {
      render(<StepTimeline steps={many} />);
      expect(screen.getAllByRole('listitem')).toHaveLength(60);
      expect(screen.getByTestId('timeline-showing')).toHaveTextContent('"shown":60,"total":200');
    });

    it('reveals the next page on request, so every step can be reached', async () => {
      render(<StepTimeline steps={many} />);
      expect(document.querySelector('[data-step="s60"]')).toBeNull();

      await userEvent.click(screen.getByTestId('timeline-show-more'));
      expect(screen.getAllByRole('listitem')).toHaveLength(120);
      expect(document.querySelector('[data-step="s60"]')).toBeTruthy();
    });

    it('reveals the rows before an anchored page too', async () => {
      render(<StepTimeline steps={many} anchorStepName="s150" />);
      expect(document.querySelector('[data-step="s100"]')).toBeNull();

      await userEvent.click(screen.getByTestId('timeline-show-earlier'));
      expect(document.querySelector('[data-step="s100"]')).toBeTruthy();
    });

    it('scrolls a deep-linked step to the top of the view, once', () => {
      const scrolled: string[] = [];
      const original = HTMLElement.prototype.scrollIntoView;
      HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
        scrolled.push(this.dataset.step ?? '');
      };
      try {
        const { rerender } = render(<StepTimeline steps={many} anchorStepName="s150" />);
        rerender(<StepTimeline steps={[...many]} anchorStepName="s150" />);
        expect(scrolled).toEqual(['s150']);
      } finally {
        HTMLElement.prototype.scrollIntoView = original;
      }
    });

    it('brings a followed link into the page and marks it', () => {
      render(<StepTimeline steps={many} focus={{ stepName: 's190', nonce: 1 }} />);
      const row = document.querySelector('[data-step="s190"]');
      expect(row).toBeTruthy();
      expect(row).toHaveAttribute('data-focused', 'true');
    });
  });

  it('offers no paging on a run that fits on one page', () => {
    render(<StepTimeline steps={[entry({ stepName: 'a' }), entry({ stepName: 'b' })]} />);
    expect(screen.queryByTestId('timeline-showing')).not.toBeInTheDocument();
    expect(screen.queryByTestId('timeline-show-more')).not.toBeInTheDocument();
  });
});
