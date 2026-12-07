/**
 * PlayerControlBar — the video player's controls as a standalone Omakase `ControlBar`
 * rendered below the picture instead of over it.
 *
 * The library builds the bar from an HTML template and wires every component in it to the
 * player: play, frame stepping, scrubber, timecode, volume, captions, playback rate,
 * fullscreen. Nothing here reimplements a control. The component supplies the template and
 * the container the library looks up by id, creates the bar when the player's
 * `controlBarHost` appears, and hands the bar's handle to the caller so marker bars can
 * draw on it (`<omakase-marker-bars>` is part of the template).
 *
 * The template is a real `<template>` element filled through `innerHTML`, never React
 * children: its content is inert, so the custom elements are not upgraded and wired a
 * second time in the document while the library clones them into the bar.
 */

import { useEffect, useMemo } from 'react';
import type { ControlBarHandle, ControlBarHost } from '@/shared/player';

import { installDocumentMarkerSelectionStyles } from '@/shared/player/markerSelectionStyles';

import {
  CONTROL_BAR_CLASS,
  controlBarIds,
  controlBarTemplateHtml,
  type ControlBarMedia,
} from './controlBarTemplate';
import './player-control-bar.css';
import './player-control-bar-light-icons.css';

export interface PlayerControlBarProps {
  /** From `useOmakasePlayer`; null until the player exists. */
  host: ControlBarHost | null;
  /** Unique per player instance. The ids the library resolves derive from it. */
  playerId: string;
  /** Playback rates offered by the rate selector. */
  playbackRates: readonly number[];
  /** Receives the bar once created, and null when it is destroyed. */
  onControlBar: (handle: ControlBarHandle | null) => void;
  /** Which control set: `audio` drops frame steps, captions, timecode toggle and fullscreen. */
  media?: ControlBarMedia;
}

export function PlayerControlBar({
  host,
  playerId,
  playbackRates,
  onControlBar,
  media = 'video',
}: PlayerControlBarProps) {
  const { containerId, templateId } = controlBarIds(playerId);
  const html = useMemo(() => controlBarTemplateHtml(playbackRates, media), [playbackRates, media]);

  useEffect(() => {
    if (!host) return;
    // The selected-marker treatment, for this bar's light-DOM marker bars.
    installDocumentMarkerSelectionStyles(`.${CONTROL_BAR_CLASS}`);
    // The elements are already in the document: effects run after commit, and the library
    // looks both up by id.
    // Omakase's own keyboard shortcuts drive the player. A page that also binds keys
    // must leave the player's to it (Space, arrows, J/K/L, ...).
    const handle = host.create({
      containerId,
      templateId,
      theme: 'DEFAULT',
      keyboardShortcutsEnabled: true,
    });
    onControlBar(handle);
    return () => {
      handle.destroy();
      onControlBar(null);
    };
  }, [host, containerId, templateId, onControlBar]);

  return (
    <>
      <div
        id={containerId}
        className={`${CONTROL_BAR_CLASS} w-full`}
        data-testid="player-control-bar"
      />
      <template id={templateId} dangerouslySetInnerHTML={{ __html: html }} />
    </>
  );
}

export default PlayerControlBar;
