/**
 * AssetCard press behaviour while its media player is playing.
 *
 * THE BUG THIS PINS
 * Arm a card's Omakase `stamp` player on the search results grid, hit play, then
 * click anywhere on the card that is not the video itself — the filename, the Type
 * row, the padding, the letterbox margin beside a `contain` thumbnail — and the app
 * navigated to the asset detail page, throwing away the thing you were watching.
 *
 * `VideoRenderer` already stops pointer and press propagation on the media wrapper,
 * so the player's own transport was never the problem and is not what these tests
 * cover. The problem is that everything AROUND the video is `CardRoot` surface, and
 * `CardRoot` opens the asset on press. Once a player is running, that surface
 * surrounds a moving picture, so an ordinary-feeling click lands on it by accident.
 *
 * WHAT IS DELIBERATELY STILL ALLOWED
 * Only PLAIN presses are suppressed. Modifier presses carry range- and
 * toggle-selection, which the GRID owns and which has nothing to do with playback,
 * so swallowing them would trade one surprise for another. The Details action stays
 * the deliberate route into the asset, and the checkbox stays the deliberate route
 * into selection — the point is to remove an ACCIDENTAL exit, not a chosen one.
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { CardConfigProvider } from '../../context/CardConfigContext';
import {
  cardPlayerIds,
  getActiveCardPlayerActions,
  __resetActiveCardPlayerForTests,
} from '../../media/activeCardPlayer';
import { AssetCard } from '../AssetCard';
import type { AssetCardData } from '../../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

// The media renderer mounts a real Omakase engine on hover. These tests are about
// the card SHELL's press semantics, so the renderer is stubbed out — and stubbing it
// also proves the shell reads playback from the shared store rather than from
// anything the renderer hands down through props.
vi.mock('../../media/MediaRenderer', () => ({
  MediaRenderer: () => <div data-testid="media-stub" />,
}));

const asset: AssetCardData = {
  id: 'a-1',
  filename: 'clip.mp4',
  fileType: 'Video',
  dateCreated: 'Jan 1, 2025',
  dateModified: 'Jan 2, 2025',
  type: 'video',
  tags: [],
};

function withConfig(ui: React.ReactNode) {
  return render(
    <CardConfigProvider screenContext="assets" sizeMode="fixed">
      {ui}
    </CardConfigProvider>
  );
}

/** Put the card's video player into the playing state the grid would. */
function startPlaying(itemId: string) {
  act(() => {
    getActiveCardPlayerActions().pin(cardPlayerIds.video(itemId));
  });
}

beforeEach(() => __resetActiveCardPlayerForTests());
afterEach(() => {
  cleanup();
  __resetActiveCardPlayerForTests();
});

describe('a plain press while this card is playing', () => {
  it('does not open the asset', async () => {
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    startPlaying(asset.id);

    await userEvent.click(screen.getByTestId('asset-card'));

    expect(onPress).not.toHaveBeenCalled();
  });

  it('opens the asset normally when nothing is playing', async () => {
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);

    await userEvent.click(screen.getByTestId('asset-card'));

    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it('opens the asset again once playback stops', async () => {
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    startPlaying(asset.id);
    act(() => {
      getActiveCardPlayerActions().unpin(cardPlayerIds.video(asset.id));
    });

    await userEvent.click(screen.getByTestId('asset-card'));

    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe('what playback must NOT change', () => {
  it('still forwards a shift-press, because that is range selection', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    startPlaying(asset.id);

    await user.keyboard('{Shift>}');
    await user.click(screen.getByTestId('asset-card'));
    await user.keyboard('{/Shift}');

    expect(onPress).toHaveBeenCalledTimes(1);
    expect(onPress.mock.calls[0][0].shiftKey).toBe(true);
  });

  it('still forwards a meta-press, because that is toggle selection', async () => {
    const user = userEvent.setup();
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    startPlaying(asset.id);

    await user.keyboard('{Meta>}');
    await user.click(screen.getByTestId('asset-card'));
    await user.keyboard('{/Meta}');

    expect(onPress).toHaveBeenCalledTimes(1);
    expect(onPress.mock.calls[0][0].metaKey).toBe(true);
  });

  it('keeps the card a tab stop while playing', () => {
    // Suppression must not be implemented by dropping `onPress`: CardRoot derives
    // its tab stop AND its focus ring from Boolean(onPress), so doing it that way
    // would silently remove the card from the tab order mid-playback and shift
    // every subsequent stop.
    withConfig(<AssetCard data={asset} onPress={vi.fn()} />);
    startPlaying(asset.id);

    expect(screen.getByTestId('asset-card')).toHaveAttribute('tabindex', '0');
  });

  it('leaves a card with no press handler out of the tab order', () => {
    // The mirror of the above: a read-only card must not become a dead tab stop
    // just because the shell now wraps the handler. CardRoot expresses
    // non-focusable as tabindex="-1" rather than omitting the attribute.
    withConfig(<AssetCard data={asset} />);

    expect(screen.getByTestId('asset-card')).toHaveAttribute('tabindex', '-1');
  });
});

describe('the suppression is scoped to the playing card', () => {
  it('does not suppress a DIFFERENT card while this one plays', async () => {
    const onPress = vi.fn();
    withConfig(<AssetCard data={{ ...asset, id: 'other-asset' }} onPress={onPress} />);
    // A sibling card is playing; the single-slot arbiter allows exactly one.
    startPlaying('a-1');

    await userEvent.click(screen.getByTestId('asset-card'));

    // Suppressing every card whenever anything plays would break the grid's
    // primary interaction for the other cards on screen.
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it('suppresses when the playing engine is the AUDIO renderer for this asset', async () => {
    // An asset card renders video OR audio depending on the asset, and the shell
    // does not know which. It must recognise its own player either way.
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    act(() => {
      getActiveCardPlayerActions().pin(cardPlayerIds.audio(asset.id));
    });

    await userEvent.click(screen.getByTestId('asset-card'));

    expect(onPress).not.toHaveBeenCalled();
  });

  it('is not fooled by merely holding the slot without playing', async () => {
    // `claim` happens on HOVER. Gating on the slot instead of on playback would
    // mean hovering a card disabled opening it — the interaction would look broken.
    const onPress = vi.fn();
    withConfig(<AssetCard data={asset} onPress={onPress} />);
    act(() => {
      getActiveCardPlayerActions().claim(cardPlayerIds.video(asset.id));
    });

    await userEvent.click(screen.getByTestId('asset-card'));

    expect(onPress).toHaveBeenCalledTimes(1);
  });
});
