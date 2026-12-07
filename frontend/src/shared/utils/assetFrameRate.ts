/**
 * The asset's timebase, resolved once and read by everything that shows a position.
 *
 * Exists so the player's readout, the frame-stepping controls, the segments panel
 * and a search result card cannot disagree about what frame a millisecond is in.
 * Before this, two call sites independently did
 * `asset.typeMetadata?.frameRate ?? 25` against a `typeMetadata` nothing
 * populated, so every one of them was wrong in the same invisible way.
 *
 * Lives in `utils`, not `player`, and that placement is deliberate: a search
 * result card needs it, and `@/shared/player`'s barrel re-exports
 * `useOmakasePlayer`, so importing this from there would pull the player's ~3.9 MB
 * vendor chunk into the search bundle.
 */

import { frameRateFromFps, type FrameRate } from './timecode';

/** The minimum an asset must expose for a timebase to be resolvable. */
export interface FrameRateSource {
  type?: string;
  typeMetadata?: unknown;
}

/**
 * Resolve an asset's frame rate, or `undefined` when it has none.
 *
 * `undefined` is a real answer, not a failure: an audio asset has no frame rate,
 * and neither does a video whose probe never reported one. Callers render
 * millisecond media time in that case (`formatMediaPosition`) rather than
 * inventing frames.
 *
 * AUDIO IS REFUSED EVEN IF A RATE IS PRESENT. A rate can appear on an audio
 * asset's technical map when the file is a stem of a video master, and honouring
 * it would put frame numbers on a waveform whose own timebase has none. The
 * OWNING asset's kind decides the format; a stem played inside a video asset
 * still resolves through that video asset, so it still gets timecode.
 */
export function resolveAssetFrameRate(
  asset: FrameRateSource | null | undefined,
  options: { dropFrame?: boolean } = {}
): FrameRate | undefined {
  if (!asset || asset.type === 'audio') return undefined;
  const metadata = asset.typeMetadata as { frameRate?: number } | undefined;
  return frameRateFromFps(metadata?.frameRate, options);
}

/**
 * Whether the probe's reported frame rate agrees with its own frame count.
 *
 * A rate and a duration and a count are three facts about the same media, and
 * `count / duration` has to land on the rate. When it does not, something in the
 * chain conformed the media without relabelling it, and every timecode derived
 * from the rate is wrong — silently, because it still looks like a timecode.
 * Callers can surface this; nothing depends on it being true.
 */
export function frameRateAgreesWithCount(
  asset: FrameRateSource | null | undefined,
  tolerance = 0.05
): boolean | undefined {
  const metadata = asset?.typeMetadata as
    | { frameRate?: number; frameCount?: number; duration?: number }
    | undefined;
  const { frameRate, frameCount, duration } = metadata ?? {};
  if (!frameRate || !frameCount || !duration) return undefined;
  return Math.abs(frameCount / duration - frameRate) < tolerance;
}
