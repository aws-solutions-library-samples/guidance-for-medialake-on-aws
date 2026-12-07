/**
 * The standalone control bar's template markup and element ids. Pure, so the control set
 * is testable without a player. Rendered by {@link ./PlayerControlBar}.
 *
 * One template for every surface that puts a player's controls outside the picture, so
 * an Omakase upgrade or a layout change lands everywhere at once. `media: 'audio'` drops
 * what has no meaning without frames or a picture: frame steps, captions, the timecode
 * toggle and fullscreen. The readout falls back to media time on its own for audio.
 */

export type ControlBarMedia = 'video' | 'audio';

/** How far the skip-back / skip-forward buttons jump, in seconds. */
export const SKIP_SECONDS = 10;

/** The template's markup. Pure, so the control set is testable without a player. */
export function controlBarTemplateHtml(
  playbackRates: readonly number[],
  media: ControlBarMedia = 'video'
): string {
  const video = media === 'video';
  // Numbers only: this string becomes markup. The rates come from typed config, but the
  // template is parsed as HTML, so anything else is dropped rather than interpolated.
  const rates = playbackRates.filter((rate) => Number.isFinite(rate) && rate > 0).join(',');
  return [
    // The marker bars come first so a bar added to it sits directly above the scrubber.
    '<omakase-marker-bars></omakase-marker-bars>',
    '<omakase-time-range>',
    '<div slot="preview">',
    ...(video ? ['<omakase-preview-thumbnail></omakase-preview-thumbnail>'] : []),
    '<omakase-time-display format="timecode"></omakase-time-display>',
    '</div>',
    '</omakase-time-range>',
    // Laid out like the player's own bar in fullscreen, so the controls stay where the eye
    // expects them: audio and speed on the left, transport centred, time and fullscreen on
    // the right.
    '<omakase-control-bar-row>',
    '<omakase-mute-button slot="left" volume-flyout="up"></omakase-mute-button>',
    ...(video ? ['<omakase-captions-toggle slot="left"></omakase-captions-toggle>'] : []),
    `<omakase-playback-rate-selector slot="left" rates="${rates}"></omakase-playback-rate-selector>`,
    // Outer pair jumps by SKIP_SECONDS, inner pair steps one frame; play in the middle.
    `<omakase-time-skip-button slot="center" unit="second" amount="-${SKIP_SECONDS}"></omakase-time-skip-button>`,
    ...(video
      ? [
          '<omakase-time-skip-button slot="center" unit="frame" amount="-1"></omakase-time-skip-button>',
        ]
      : []),
    '<omakase-play-button slot="center"></omakase-play-button>',
    ...(video
      ? [
          '<omakase-time-skip-button slot="center" unit="frame" amount="1"></omakase-time-skip-button>',
        ]
      : []),
    `<omakase-time-skip-button slot="center" unit="second" amount="${SKIP_SECONDS}"></omakase-time-skip-button>`,
    // Editable: clicking the readout lets the user type a timecode to seek to — the job the
    // in-player floating timecode did before it moved off the picture.
    '<omakase-time-display slot="right" format="timecode" withduration editable></omakase-time-display>',
    ...(video
      ? [
          '<omakase-time-toggle slot="right"></omakase-time-toggle>',
          '<omakase-fullscreen-button slot="right"></omakase-fullscreen-button>',
        ]
      : []),
    // Hidden, for their keyboard shortcuts only: Omakase binds a shortcut only when its
    // control is in the bar, and a hidden control keeps its shortcut. Shift+←/→ step ten
    // frames, Home/End jump to the ends, Ctrl/⌘+← rewinds and plays, Ctrl/⌘+→ plays and
    // rewinds. See OMAKASE_PLAYER_SHORTCUTS for the full list.
    ...(video
      ? [
          '<omakase-time-skip-button slot="center" unit="frame" amount="-10" hidden></omakase-time-skip-button>',
          '<omakase-time-skip-button slot="center" unit="frame" amount="10" hidden></omakase-time-skip-button>',
        ]
      : []),
    '<omakase-home-button slot="center" hidden></omakase-home-button>',
    '<omakase-end-button slot="center" hidden></omakase-end-button>',
    '<omakase-rewind-and-play-button slot="center" hidden></omakase-rewind-and-play-button>',
    '<omakase-play-and-rewind-button slot="center" hidden></omakase-play-and-rewind-button>',
    '</omakase-control-bar-row>',
  ].join('');
}

/** Class of the control bar's container; `player-control-bar.css` is scoped to it. */
export const CONTROL_BAR_CLASS = 'ml-player-control-bar';

/**
 * Prefix of the control bar's element ids.
 *
 * Deliberately NOT the player id as a prefix: `omakase-player.css` styles its mount with
 * `[id^='omakase-player-'] { position: absolute; inset: 0; display: flex; background: black }`,
 * and an id starting with the player id matched it — the `<template>` became a full-stage
 * black box over the video and the bar was pulled up over the picture. Found by the
 * deployed end-to-end run; pinned by `PlayerControlBar.test.tsx`.
 */
export const CONTROL_BAR_ID_PREFIX = 'ml-control-bar-';

/** Ids the library looks the container and template up by. Unique per player instance. */
export function controlBarIds(playerId: string) {
  return {
    containerId: `${CONTROL_BAR_ID_PREFIX}${playerId}`,
    templateId: `${CONTROL_BAR_ID_PREFIX}template-${playerId}`,
  };
}
