/**
 * Map a file format we already KNOW onto Omakase's `fileFormatType` load option.
 *
 * ## Why tell the player something it can detect
 *
 * Omakase resolves a source's format by probing, in order: the URL extension, a `HEAD`
 * request's `Content-Type`, then a media-metadata read. Every one of those can fail for
 * reasons that have nothing to do with the bytes being playable —
 *
 * - the extension probe runs `new URL(url)`, which throws on a relative URL,
 * - `.mp4` is registered for BOTH `MP4` (video/mp4) and `MP4_AUDIO` (audio/mp4), so the
 *   extension alone is ambiguous and the HEAD request is what disambiguates them,
 * - that HEAD goes to the media plane, which is cookie-gated and observed to fail in the
 *   browser even where the subsequent ranged GETs succeed.
 *
 * When the whole chain comes up empty the player has no format, cannot choose an engine,
 * and renders black. `fileFormatType` short-circuits all of it: the library documents it
 * as *"explicitly set the file format instead of auto-detecting from the source URL"*,
 * taking precedence over `mainMediaType`.
 *
 * And we are not guessing. `POST /assets/{id}/resolve` returns the resolved component's
 * `format` — the platform's own record of what it produced — which the playback layer
 * already parses and, until now, threw away for playback purposes.
 *
 * ## Deliberately partial
 *
 * Returns `undefined` for anything not mapped, which restores the library's own detection
 * rather than asserting a format we are not sure of. A wrong hint is worse than no hint:
 * it takes precedence, so it would make the player commit to the wrong engine. The map is
 * therefore only the containers this platform's pipelines actually emit plus the common
 * connector sources, and `mp4` resolves to video — which is what `proxy/viewing` is for.
 */

/**
 * Omakase `FileFormatType` values this platform can assert.
 *
 * Spelled as string literals rather than imported from the library: the enum lives in the
 * player bundle, and this module is imported by the playback layer, which must not pull
 * ~1MB of player code into a route that may never mount a player.
 */
export type OmakaseFileFormat =
  'HLS' | 'DASH' | 'MP4' | 'MKV' | 'WEBM' | 'MOV' | 'MP3' | 'AAC' | 'WAV' | 'FLAC' | 'OGG';

/**
 * Formats keyed by the lower-cased `format` the asset resolver reports.
 *
 * `m4a` → `AAC` rather than `MP4_AUDIO`: both are MP4-contained audio, and the library
 * treats `MP4_AUDIO` as "the audio track of an MP4 the video engine opened", which is not
 * what a standalone `.m4a` is.
 */
const BY_FORMAT: Readonly<Record<string, OmakaseFileFormat>> = {
  // Video containers.
  mp4: 'MP4',
  m4v: 'MP4',
  mov: 'MOV',
  qt: 'MOV',
  mkv: 'MKV',
  webm: 'WEBM',
  // Adaptive manifests.
  m3u8: 'HLS',
  hls: 'HLS',
  mpd: 'DASH',
  dash: 'DASH',
  // Audio.
  mp3: 'MP3',
  aac: 'AAC',
  m4a: 'AAC',
  wav: 'WAV',
  flac: 'FLAC',
  ogg: 'OGG',
  oga: 'OGG',
};

/**
 * The Omakase format for a resolver-reported `format`, or `undefined` to let the library
 * detect it.
 *
 * Tolerant of the shapes the field arrives in — upper case, padded, or carrying a leading
 * dot (`".MP4"`) — because it is a value from the wire, not a literal.
 */
export function toOmakaseFileFormat(
  format: string | undefined | null
): OmakaseFileFormat | undefined {
  if (!format) return undefined;
  const normalized = format.trim().toLowerCase().replace(/^\./, '');
  return BY_FORMAT[normalized];
}

/** Formats the library routes to its audio-file engine rather than the MP4/HLS video engines. */
const AUDIO_FORMATS: ReadonlySet<OmakaseFileFormat> = new Set(['MP3', 'AAC', 'WAV', 'FLAC', 'OGG']);

/**
 * Whether a load may carry `forceSkipMetadataResolution: true`.
 *
 * ## What the option removes, and why it matters here
 *
 * Even with `fileFormatType` supplied, the MP4 engine opens a mediabunny `Input` over the
 * media URL to read track lists, the first sample's timestamp and the audio channel count
 * (`Mp4PlayerController.loadMainMedia`). That `Input` is created in a closure and never
 * disposed — not on load completion, not on `unloadMainMedia`, not on `destroy()`. On a
 * server that honours ranges it costs one aborted ~0.5 MiB request. Behind a proxy that
 * answers `Range:` with a `200` (TLS-inspecting enterprise gateways do this), mediabunny
 * switches to streaming the whole body and nothing ever cancels the reader: the download
 * runs to the end of the file and stays open after the viewer has navigated away.
 * `forceSkipMetadataResolution` replaces that read with defaults, so the only request left
 * is the `<video>` element's own, which the browser does abort on teardown.
 *
 * ## Why it is derived rather than exposed
 *
 * The library hard-fails rather than degrades when the flag is set without what it needs:
 * a video load with no `frameRate` errors with "Could not infer frame rate and none was
 * provided", and a load with no `fileFormatType` cannot choose an engine. A caller passing
 * the flag by hand would turn a missing probe value into a black player. Deriving it from
 * the two hints the caller already supplies means it can only ever be set when it is safe.
 *
 * ## What the defaults cost
 *
 * `initSegmentTimeOffset` becomes 0 (first presentation timestamp; 0 for MediaConvert's
 * zero-based progressive output), `hasVideo`/`hasAudio` both read `true` (a silent proxy
 * gains a phantom audio entry in track state — nothing in our chroming lists tracks), and
 * the channel count defaults to stereo (informational; the output graph sizes itself from
 * the hardware). None of these affect byte-range behaviour or playback itself.
 */
export function canSkipMetadataResolution(
  format: OmakaseFileFormat | undefined,
  frameRate: number | string | undefined
): boolean {
  if (format === undefined) return false;
  // Adaptive manifests resolve frame rate and init time from their segments; leave the
  // library's own HLS/DASH handling alone.
  if (format === 'HLS' || format === 'DASH') return false;
  if (AUDIO_FORMATS.has(format)) return true;
  return frameRate != null && frameRate !== '';
}
