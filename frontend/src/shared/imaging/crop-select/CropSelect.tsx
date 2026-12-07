/**
 * CropSelect — react-easy-crop wrapper, RECT adapter.
 *
 * Renders a pan/zoom crop surface over a displayed derivative (viewing
 * proxy) and reports the selected region as a MASTER-pixel rect — the
 * shape the thumbnail-crop endpoint and the `image-proxy-thumbnail` node
 * consume. Scaling displayed→master happens here (`toMasterRect`), so
 * callers never touch coordinate conversion.
 *
 * Boundary rules: this module imports NO viewer-* or
 * image-adjust code — react-easy-crop only.
 */

import { useCallback, useRef, useState } from 'react';
import Cropper, { type Area, type MediaSize } from 'react-easy-crop';
import { clsx } from 'clsx';
import { toMasterRect, type PixelRect } from './rect';

export interface CropSelectProps {
  /** The displayed derivative (unsigned /media/proxy/* path or URL). */
  imageUrl: string;
  /** Crop box aspect (width/height), e.g. 1 for square. */
  aspect: number;
  /** Master pixel dimensions; absent ⇒ displayed space = master space. */
  masterWidthPx?: number;
  masterHeightPx?: number;
  /** Fires on every crop settle with the MASTER-px rect. */
  onRectChange: (rect: PixelRect) => void;
  className?: string;
}

export function CropSelect({
  imageUrl,
  aspect,
  masterWidthPx,
  masterHeightPx,
  onRectChange,
  className,
}: CropSelectProps) {
  const [crop, setCrop] = useState({ x: 0, y: 0 });
  const [zoom, setZoom] = useState(1);
  // Natural size of the loaded derivative — the displayed→master scale basis.
  const naturalSizeRef = useRef<{ width: number; height: number } | null>(null);

  const handleMediaLoaded = useCallback((mediaSize: MediaSize) => {
    naturalSizeRef.current = { width: mediaSize.naturalWidth, height: mediaSize.naturalHeight };
  }, []);

  const handleCropComplete = useCallback(
    (_area: Area, croppedAreaPixels: Area) => {
      const natural = naturalSizeRef.current;
      if (!natural) return;
      onRectChange(
        toMasterRect(
          croppedAreaPixels,
          natural.width,
          natural.height,
          masterWidthPx,
          masterHeightPx
        )
      );
    },
    [onRectChange, masterWidthPx, masterHeightPx]
  );

  return (
    <div className={clsx('relative h-full w-full', className)} data-testid="crop-select">
      <Cropper
        image={imageUrl}
        crop={crop}
        zoom={zoom}
        aspect={aspect}
        onCropChange={setCrop}
        onZoomChange={setZoom}
        onMediaLoaded={handleMediaLoaded}
        onCropComplete={handleCropComplete}
        showGrid
      />
    </div>
  );
}
