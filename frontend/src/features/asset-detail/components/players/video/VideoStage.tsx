/**
 * VideoStage — the video player above a resizable marker-timeline drawer.
 *
 * The editing-software layout: the video opens at the column's full width, and the
 * drawer below it takes what that leaves. A handle between them drags the split — up
 * for more lanes, down for more picture — and the chosen height is remembered.
 * Double-clicking the handle (or Home) restores the default. A drawer that needs less
 * than its height (few lanes, a collapsed group, the timeline collapsed) gives the rest
 * back to the video.
 *
 * The lanes line up with the drawer's own time ruler, not with the player's scrubber,
 * so the timeline keeps its label column without costing the video any width.
 *
 * Under the player box sits a footer row (see `playerFooterSlot`) for a player's status
 * about its media. It takes its own height off the stage like the Reframe toolbar, so the
 * box keeps the picture's exact shape: inside the box, that status shortened the mount
 * under a player whose height follows its width, and covered its control bar.
 */

import { useLayoutEffect, useRef, useState, type ReactNode, type SyntheticEvent } from 'react';
import { clsx } from 'clsx';

import { useI18n } from '@/i18n';

import { MarkerTimeline } from './MarkerTimeline';
import { readStored, writeStored } from './markerTimelineModel';
import { PlayerFooterSlotContext } from './playerFooterSlot';
import { layoutStage, mediaShape, videoAspect } from './videoStageLayout';

/** Height of the drag handle, in px. */
const HANDLE_PX = 10;

/** Keyboard step for the handle, in px. */
const KEY_STEP_PX = 24;

export interface VideoStageProps {
  assetId: string;
  /** The asset's `typeMetadata` — width/height give the picture's shape. */
  typeMetadata?: unknown;
  onSeek?: (seconds: number) => void;
  /** The player itself (PlayerContainer). */
  children: ReactNode;
  /**
   * Receives the element over the picture (inside the player box) that a mode such as
   * Reframe portals its overlay into. Always mounted, so the player tree never changes.
   */
  overlaySlotRef?: (element: HTMLDivElement | null) => void;
  /** Receives the element between the player and the drawer (the Reframe toolbar). */
  toolbarSlotRef?: (element: HTMLDivElement | null) => void;
}

/** Observe an element's content-box size. */
function useSize<T extends HTMLElement>() {
  const ref = useRef<T | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize((current) =>
        current.width === width && current.height === height ? current : { width, height }
      );
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, size] as const;
}

export function VideoStage({
  assetId,
  typeMetadata,
  onSeek,
  children,
  overlaySlotRef,
  toolbarSlotRef,
}: VideoStageProps) {
  const { t } = useI18n(['assets']);
  const [stageRef, stage] = useSize<HTMLDivElement>();
  const [drawerRef, drawerSize] = useSize<HTMLDivElement>();
  // The Reframe toolbar takes its own height off the top before video and drawer split
  // the rest, so opening it never pushes the drawer out of the stage.
  const [toolbarRef, toolbarSize] = useSize<HTMLDivElement>();
  const toolbarHeight = toolbarSize.height;
  // The footer row under the player box; empty (0 px) unless a player portals into it.
  const [footerRef, footerSize] = useSize<HTMLDivElement>();
  const [footerSlot, setFooterSlot] = useState<HTMLDivElement | null>(null);
  const [preferred, setPreferred] = useState<number | null>(() => {
    const stored = readStored<number | null>('drawerHeight', null);
    return typeof stored === 'number' && stored > 0 ? stored : null;
  });
  const [dragging, setDragging] = useState<{ startY: number; startDrawer: number } | null>(null);

  // The box takes the shape of the picture actually playing. A file loaded from the
  // Files panel (a 9:16 reframed copy, say) has another shape than the asset's own media:
  // sized from `typeMetadata` alone, the box stayed 16:9, the player stretched the
  // portrait picture to the box's width and pushed its controls out of view.
  const [mediaAspect, setMediaAspect] = useState<number | null>(null);
  const aspect = mediaAspect ?? videoAspect(typeMetadata);
  const onMediaShape = (event: SyntheticEvent<HTMLDivElement>) => {
    const target = event.target;
    if (!(target instanceof HTMLVideoElement)) return;
    const next = mediaShape(target.videoWidth, target.videoHeight);
    if (next !== null) setMediaAspect((current) => (current === next ? current : next));
  };
  const layout = layoutStage(
    {
      stageWidth: stage.width,
      stageHeight: Math.max(0, stage.height - toolbarHeight - footerSize.height),
      handle: HANDLE_PX,
      aspect,
      preferredDrawer: preferred,
    },
    drawerSize.height
  );
  const hasDrawer = drawerSize.height > 0;

  const commit = (height: number | null) => {
    setPreferred(height);
    writeStored('drawerHeight', height);
  };
  const clampToLayout = (height: number) =>
    layout ? Math.min(layout.maxDrawer, Math.max(layout.minDrawer, height)) : height;

  return (
    // Scrolls vertically only when a tall toolbar does not fit under the picture (the
    // Reframe editor on a phone): clipped, its Save and Render buttons were unreachable.
    <div
      ref={stageRef}
      className="relative flex h-full min-h-0 flex-col items-center overflow-x-hidden overflow-y-auto"
      data-testid="video-stage"
    >
      <div
        className="relative flex-shrink-0 overflow-hidden"
        // Before the first measurement, fill the width at the picture's shape so the
        // player never mounts into a zero-sized box.
        style={
          layout
            ? { width: layout.video.width, height: layout.video.height }
            : { width: '100%', aspectRatio: String(aspect) }
        }
        data-testid="player-box"
        // `loadedmetadata` does not bubble; the capture phase sees it. It fires for every
        // new source, so switching files re-reads the shape.
        onLoadedMetadataCapture={onMediaShape}
      >
        <PlayerFooterSlotContext.Provider value={footerSlot}>
          {children}
        </PlayerFooterSlotContext.Provider>
        <div
          ref={overlaySlotRef}
          className="pointer-events-none absolute inset-0"
          data-testid="stage-overlay"
        />
      </div>
      {/* Always mounted (empty unless a player portals into it): useSize observes at mount. */}
      <div
        ref={(element) => {
          footerRef.current = element;
          setFooterSlot(element);
        }}
        className="flex-shrink-0"
        style={{ width: layout ? layout.video.width : '100%' }}
        data-testid="player-footer"
      />
      {/* Always mounted (empty when closed): useSize observes at mount. */}
      <div
        ref={(element) => {
          toolbarRef.current = element;
          toolbarSlotRef?.(element);
        }}
        className="w-full flex-shrink-0"
        data-testid="stage-toolbar"
      />

      {hasDrawer && layout ? (
        <div
          role="separator"
          aria-orientation="horizontal"
          aria-label={t('DETAIL.SHELL.SEGMENTS.TIMELINE_RESIZE')}
          aria-valuemin={Math.round(layout.minDrawer)}
          aria-valuemax={Math.round(layout.maxDrawer)}
          aria-valuenow={Math.round(layout.drawer)}
          tabIndex={0}
          className={clsx(
            'group flex w-full flex-shrink-0 cursor-row-resize touch-none items-center justify-center',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded-sm'
          )}
          style={{ height: HANDLE_PX }}
          onPointerDown={(event) => {
            event.currentTarget.setPointerCapture?.(event.pointerId);
            setDragging({ startY: event.clientY, startDrawer: layout.drawer });
          }}
          onPointerMove={(event) => {
            if (!dragging) return;
            setPreferred(clampToLayout(dragging.startDrawer + (dragging.startY - event.clientY)));
          }}
          onPointerUp={() => {
            if (dragging) commit(preferred);
            setDragging(null);
          }}
          onPointerCancel={() => setDragging(null)}
          onDoubleClick={() => commit(null)}
          onKeyDown={(event) => {
            if (event.key === 'ArrowUp') commit(clampToLayout(layout.drawer + KEY_STEP_PX));
            else if (event.key === 'ArrowDown') commit(clampToLayout(layout.drawer - KEY_STEP_PX));
            else if (event.key === 'Home') commit(null);
            else return;
            event.preventDefault();
          }}
          data-testid="timeline-resize-handle"
        >
          <span
            className={clsx(
              'h-1 w-10 rounded-full bg-border transition-colors group-hover:bg-text-tertiary',
              dragging && 'bg-primary'
            )}
            aria-hidden="true"
          />
        </div>
      ) : null}

      <div
        ref={drawerRef}
        className="flex min-h-0 w-full flex-shrink-0 flex-col"
        style={{ maxHeight: layout ? layout.drawer : '40%' }}
        data-testid="timeline-drawer"
      >
        <MarkerTimeline assetId={assetId} onSeek={onSeek} />
      </div>
    </div>
  );
}
