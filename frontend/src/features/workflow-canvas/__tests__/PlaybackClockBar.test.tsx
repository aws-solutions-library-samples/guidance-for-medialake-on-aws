/**
 * PlaybackClockBar — Unit Tests (transport gating).
 *
 * The transport renders scrub/play for finished runs and verified-complete
 * recordings; a run still executing shows a labeled live overlay. Coverage
 * status is visible in both.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { PlaybackClockBar } from '../components/PlaybackClockBar';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const T0 = Date.parse('2026-08-08T10:00:00.000+00:00');
const BOUNDS = { startMs: T0, endMs: T0 + 100_000 };

describe('PlaybackClockBar', () => {
  it('renders the scrub transport for a verified-complete recording', () => {
    render(
      <PlaybackClockBar
        gate="scrub"
        bounds={BOUNDS}
        positionMs={T0 + 42_000}
        onPositionChange={() => {}}
        playback={{ coverage: 'complete' }}
        terminal
      />
    );
    expect(screen.getByTestId('playback-clock-bar')).toBeInTheDocument();
    expect(screen.getByText('00:42 / 01:40')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PLAY' })
    ).toBeInTheDocument();
  });

  it('plays a partial recording with its coverage status visible', () => {
    render(
      <PlaybackClockBar
        gate="scrub"
        bounds={BOUNDS}
        positionMs={T0}
        onPositionChange={() => {}}
        playback={{ coverage: 'partial' }}
        terminal
      />
    );
    expect(screen.getByTestId('playback-clock-bar')).toBeInTheDocument();
    expect(screen.queryByTestId('playback-live-tail')).not.toBeInTheDocument();
    expect(screen.getByText('PIPELINES.PLAYBACK.COVERAGE.PARTIAL')).toBeInTheDocument();
  });

  it('renders a labeled live overlay — never a scrubber — while catching up', () => {
    render(
      <PlaybackClockBar
        gate="live_tail"
        bounds={BOUNDS}
        positionMs={T0}
        onPositionChange={() => {}}
        playback={{ coverage: 'partial' }}
        terminal={false}
      />
    );
    expect(screen.getByTestId('playback-live-tail')).toBeInTheDocument();
    expect(screen.queryByTestId('playback-clock-bar')).not.toBeInTheDocument();
    // Coverage status is visible on the overlay.
    expect(screen.getByText('PIPELINES.PLAYBACK.COVERAGE.PARTIAL')).toBeInTheDocument();
  });

  it('defaults the speed to the recording length until the user picks one', () => {
    // A 2 s recording plays at 1×; a 100 s one at 10×.
    const { unmount } = render(
      <PlaybackClockBar
        gate="scrub"
        bounds={{ startMs: T0, endMs: T0 + 2_000 }}
        positionMs={T0}
        onPositionChange={() => {}}
        terminal
      />
    );
    expect(
      screen.getByRole('button', { name: /PIPELINES.PLAYBACK.CLOCK.SPEED/ })
    ).toHaveTextContent('1×');
    unmount();
    render(
      <PlaybackClockBar
        gate="scrub"
        bounds={BOUNDS}
        positionMs={T0}
        onPositionChange={() => {}}
        terminal
      />
    );
    expect(
      screen.getByRole('button', { name: /PIPELINES.PLAYBACK.CLOCK.SPEED/ })
    ).toHaveTextContent('10×');
  });

  it('renders nothing when there is nothing recorded to play', () => {
    const { container } = render(
      <PlaybackClockBar
        gate="unavailable"
        bounds={null}
        positionMs={0}
        onPositionChange={() => {}}
        terminal
      />
    );
    expect(container.firstChild).toBeNull();
  });

  it('restart returns the clock to the recorded start', () => {
    const onPositionChange = vi.fn();
    render(
      <PlaybackClockBar
        gate="scrub"
        bounds={BOUNDS}
        positionMs={T0 + 50_000}
        onPositionChange={onPositionChange}
        terminal
      />
    );
    fireEvent.click(screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.RESTART' }));
    expect(onPositionChange).toHaveBeenCalledWith(BOUNDS.startMs);
  });

  describe('before the recording is loaded', () => {
    const bar = (overrides: Record<string, unknown> = {}) => {
      const onEngage = vi.fn();
      const onPositionChange = vi.fn();
      render(
        <PlaybackClockBar
          gate="scrub"
          bounds={BOUNDS}
          positionMs={BOUNDS.endMs}
          onPositionChange={onPositionChange}
          terminal
          engaged={false}
          onEngage={onEngage}
          {...overrides}
        />
      );
      return { onEngage, onPositionChange };
    };

    it('is already drawn, with no mode to enter first', () => {
      bar();
      expect(screen.getByTestId('playback-clock-bar')).toBeInTheDocument();
    });

    it('asks for the recording on the first Play, without starting to play yet', () => {
      const { onEngage, onPositionChange } = bar();
      fireEvent.click(screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PLAY' }));
      expect(onEngage).toHaveBeenCalledWith({ play: true });
      // Nothing is played or moved: there is nothing recorded to derive from yet.
      expect(onPositionChange).not.toHaveBeenCalled();
      expect(
        screen.queryByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PAUSE' })
      ).not.toBeInTheDocument();
    });

    it('asks for the recording on Restart too, without playing', () => {
      const { onEngage } = bar();
      fireEvent.click(screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.RESTART' }));
      expect(onEngage).toHaveBeenCalledWith({ play: false });
    });

    it('does not ask again once the recording is here', () => {
      const onEngage = vi.fn();
      render(
        <PlaybackClockBar
          gate="scrub"
          bounds={BOUNDS}
          positionMs={BOUNDS.endMs}
          onPositionChange={() => {}}
          terminal
          engaged
          onEngage={onEngage}
        />
      );
      fireEvent.click(screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PLAY' }));
      expect(onEngage).not.toHaveBeenCalled();
      expect(
        screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PAUSE' })
      ).toBeInTheDocument();
    });

    it('starts playing from the beginning when it arrives as the answer to a Play press', () => {
      const onPositionChange = vi.fn();
      render(
        <PlaybackClockBar
          gate="scrub"
          bounds={BOUNDS}
          positionMs={BOUNDS.endMs}
          onPositionChange={onPositionChange}
          terminal
          engaged
          autoPlay
        />
      );
      expect(onPositionChange).toHaveBeenCalledWith(BOUNDS.startMs);
      expect(
        screen.getByRole('button', { name: 'PIPELINES.PLAYBACK.CLOCK.PAUSE' })
      ).toBeInTheDocument();
    });
  });
});
