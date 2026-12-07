/** Reframe mode, portalled into the VideoStage's overlay and toolbar slots. */
import { createPortal } from 'react-dom';

import { useReframeEditor, type ReframeEditorAsset } from './useReframeEditor';

/**
 * The editor rendered into the VideoStage's two slots through portals. Mounted only while
 * Reframe mode is open, OUTSIDE the player's tree, so opening or closing it never remounts
 * the player (which would lose the playhead and reload the media).
 */
export function ReframeEditorPortal({
  asset,
  onSeek,
  overlaySlot,
  toolbarSlot,
}: {
  asset: ReframeEditorAsset;
  onSeek: (seconds: number) => void;
  overlaySlot: HTMLElement;
  toolbarSlot: HTMLElement;
}) {
  const { overlay, toolbar } = useReframeEditor(asset, onSeek);
  return (
    <>
      {overlay ? createPortal(overlay, overlaySlot) : null}
      {createPortal(toolbar, toolbarSlot)}
    </>
  );
}
