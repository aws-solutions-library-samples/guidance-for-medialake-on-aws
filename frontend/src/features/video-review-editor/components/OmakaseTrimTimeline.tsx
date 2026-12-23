/**
 * OmakaseTrimTimeline — the reference-player-style timeline zone.
 *
 * Renders the Omakase Player library TIMELINE (scrubber lane with playhead +
 * click-to-seek, like byomakase/omakase-reference-player's south pole) with one
 * marker lane holding a single editable SPAN marker: the trim range. Dragging
 * the span's in/out handles dispatches trim commands; trim commands from
 * elsewhere (Set in / Set out buttons, reset) move the marker.
 *
 * The document stays the source of truth: the marker is a
 * view of `TrimState`, synced both ways with echo suppression, and every
 * mutation flows through the `updateTrim` command dispatcher.
 */

import { useEffect, useRef } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import type { SpanMs, TimelineHandle, TimelineHost, TrimMarkerLaneHandle } from '@/shared/player';
import { useMarkerPalette } from '@/shared/player/useMarkerPalette';
import { applySpan, type TrimState } from '../trimModel';

/** The app's body font for canvas text (Konva cannot read CSS variables). */
function bodyFontFamily(): string {
  if (typeof document === 'undefined') return 'Arial';
  const family = getComputedStyle(document.body).fontFamily;
  return family || 'Arial';
}

export interface OmakaseTrimTimelineProps {
  trim: TrimState;
  updateTrim: (command: (s: TrimState) => TrimState) => void;
  /** Timeline port from `useOmakasePlayer` (null until the player exists). */
  timelineHost: TimelineHost | null;
  /** Video loaded — the timeline needs the media's duration to lay out. */
  isReady: boolean;
  /** Unique per player instance; derives the timeline container element id. */
  playerId: string;
  disabled?: boolean;
  className?: string;
}

export function OmakaseTrimTimeline({
  trim,
  updateTrim,
  timelineHost,
  isReady,
  playerId,
  disabled = false,
  className,
}: OmakaseTrimTimelineProps) {
  const { t } = useI18n('review');
  const palette = useMarkerPalette();
  const timelineElementId = `${playerId}-timeline`;

  const laneRef = useRef<TrimMarkerLaneHandle | null>(null);
  /** Last span received FROM the timeline — suppresses the write-back echo. */
  const lastTimelineSpanRef = useRef<SpanMs | null>(null);
  /** Latest values for the create effect, without re-creating the timeline. */
  const trimRef = useRef(trim);
  const updateTrimRef = useRef(updateTrim);
  // Declared before the effects that read them, so they are current when those run.
  useEffect(() => {
    trimRef.current = trim;
    updateTrimRef.current = updateTrim;
  });

  const markerColor = palette.annotations.base;

  // Create the timeline + trim lane once per player instance (host identity
  // is tied to the player's lifetime). Recreated only if the player is.
  useEffect(() => {
    if (!timelineHost || !isReady) return;

    let cancelled = false;
    let handle: TimelineHandle | null = null;
    let unsubscribe: (() => void) | null = null;

    void timelineHost
      .create({
        htmlElementId: timelineElementId,
        config: { scrubberClickSeek: true },
        // Complete dark styling: the library defaults are a light desktop
        // theme (white fills, Arial, red playhead, 200px pane) — every value
        // the eye lands on is overridden, the same approach as the reference
        // player's TIMELINE_CONFIG_STYLE_COLORS (byomakase/omakase-reference-player).
        style: {
          textFontFamily: bodyFontFamily(),
          stageMinWidth: 320,
          stageMinHeight: 90,
          backgroundFill: '#101018',
          backgroundOpacity: 1,
          headerHeight: 0,
          headerMarginBottom: 0,
          headerBackgroundFill: '#101018',
          footerHeight: 6,
          footerMarginTop: 0,
          footerBackgroundFill: '#101018',
          leftPaneWidth: 140,
          rightPaneMarginLeft: 12,
          rightPaneMarginRight: 12,
          rightPaneClipPadding: 12,
          // Playhead + scrubber treatment (reference player vocabulary).
          playheadFill: '#38bdf8',
          playheadPlayProgressFill: '#2563eb',
          playheadPlayProgressOpacity: 0.35,
          playheadBufferedFill: '#3f3f4d',
          playheadBufferedOpacity: 1,
          playheadBackgroundFill: '#52525f',
          playheadBackgroundOpacity: 0.6,
          playheadTextFill: '#e4e4ee',
          playheadTextFontSize: 11,
          scrubberFill: '#9d9dae',
          scrubberSnappedFill: '#a3e635',
          scrubberTextFill: '#e4e4ee',
          scrubberTextFontSize: 11,
          scrubberHeight: 34,
          scrubberMarginBottom: 6,
          loadingAnimationTheme: 'dark',
        },
        scrubberStyle: {
          height: 34,
          backgroundFill: '#181822',
          leftBackgroundFill: '#14141d',
          rightBackgroundFill: '#181822',
          descriptionTextFill: '#a6a6b5',
          tickFill: '#5b5b6b',
          timecodeFill: '#a6a6b5',
          timecodeFontSize: 10,
        },
      })
      .then((created) => {
        if (cancelled) {
          created.destroy();
          return;
        }
        handle = created;
        const lane = created.addTrimLane({
          description: t('VIDEO_EDITOR.TRIM_LANE'),
          locked: disabled,
          style: {
            height: 40,
            marginBottom: 0,
            backgroundFill: '#14141d',
            backgroundOpacity: 1,
            leftBackgroundFill: '#14141d',
            rightBackgroundFill: '#1c1c27',
            descriptionTextFill: '#e4e4ee',
            descriptionTextFontSize: 12,
            markerColor,
            markerSymbol: 'triangle',
            markerSymbolSize: 14,
            markerLineStrokeWidth: 2,
            markerLineOpacity: 0.9,
            markerAreaOpacity: 0.18,
            markerHandleAreaOpacity: 0.8,
          },
        });
        laneRef.current = lane;

        // Seed the marker from the CURRENT trim document.
        const seed = trimRef.current;
        lane.setSpan({ startMs: seed.inMs, endMs: seed.outMs }, t('VIDEO_EDITOR.TRIM_LANE'));

        // Handle drags → trim commands.
        unsubscribe = lane.onSpanChange((span) => {
          if (span.endMs - span.startMs <= 0) return;
          lastTimelineSpanRef.current = span;
          updateTrimRef.current((s) => applySpan(s, span));
        });
      })
      .catch((error: unknown) => {
        logger.warn('[OmakaseTrimTimeline] timeline creation failed', {
          playerId,
          error: error instanceof Error ? error.message : String(error),
        });
      });

    return () => {
      cancelled = true;
      unsubscribe?.();
      laneRef.current = null;
      lastTimelineSpanRef.current = null;
      handle?.destroy();
      handle = null;
    };
    // markerColor/disabled are creation-time inputs; changing theme mid-session
    // keeps the existing lane color rather than rebuilding the timeline.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timelineHost, isReady, timelineElementId, playerId, t]);

  // Trim document → marker (skip when the change came FROM the timeline).
  useEffect(() => {
    const lane = laneRef.current;
    if (!lane) return;
    const echo = lastTimelineSpanRef.current;
    if (echo && echo.startMs === trim.inMs && echo.endMs === trim.outMs) return;
    lane.setSpan({ startMs: trim.inMs, endMs: trim.outMs });
  }, [trim.inMs, trim.outMs]);

  return (
    <div
      id={timelineElementId}
      data-testid="omakase-trim-timeline"
      className={clsx('w-full overflow-hidden rounded-md', className)}
    />
  );
}
