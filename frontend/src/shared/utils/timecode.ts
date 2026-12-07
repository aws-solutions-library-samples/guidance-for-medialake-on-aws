/**
 * Media time formatting: SMPTE timecode for video, ISO media time for audio.
 *
 * WHY NOT OMAKASE'S CONVERTER
 * Omakase v1 already models this properly — `MediaTemporalFormat.TIMECODE`
 * ("SMPTE-style timecode string… Requires a known frame rate"),
 * `MediaTemporalFormat.MEDIA_TIME` ("ISO 8601 time-of-day string without date,
 * milliseconds to 3 decimal places") and a player-independent
 * `MediaTemporalConverter.create({frameRateModel, ffomTimecodeModel, duration})`.
 * Using it here would be the obvious call, and it is the right call INSIDE the
 * player, which already loads the library.
 *
 * It is the wrong call for a search result card. `@byomakase/omakase-player`
 * builds into its own ~3.9 MB vendor chunk that only the asset-detail route
 * pulls today; importing one converter from a card would make every search
 * results page download the player. So the formatting rules are reimplemented
 * here — 60 lines of pure arithmetic, no dependency — and the FORMATS mirror
 * Omakase's definitions exactly so the card and the player agree on the same
 * frame for the same millisecond.
 *
 * THE TWO FORMATS, AND WHY THE ASSET KIND CHOOSES
 * Video gets SMPTE `HH:MM:SS:FF` (or `HH:MM:SS;FF` drop-frame), because a frame
 * is the addressable unit an editor, a QC report and the player's own readout
 * all agree on.
 *
 * Audio gets `HH:MM:SS.mmm`. Not a stylistic choice: SMPTE timecode is defined
 * against a frame rate, and an audio-only asset has none. Rendering `:12` frames
 * on a waveform means inventing a rate — usually 25 or 30 — and every frame
 * number that follows is fiction. Milliseconds are what the source actually
 * knows.
 *
 * An audio STEM of a video asset is still on the video's timebase, so callers
 * key the format off the OWNING ASSET's kind, not the representation being
 * played (see {@link formatMediaPosition}).
 */

/**
 * A frame rate as timecode arithmetic needs it — rational, not decimal.
 *
 * `29.97` is a label, not a rate: the rate is 30000/1001, and the difference
 * accumulates to about 3.6 s per hour. Frame indices computed from the decimal
 * drift off the source's own numbering, which is the whole reason this type
 * carries the fraction rather than a float.
 *
 * `nominal` is the timecode COUNTING base (30 for 29.97, 24 for 23.976): the
 * label rolls over at 30 frames even though only 29.97 elapse per second. That
 * mismatch is exactly what drop-frame exists to reconcile.
 */
export interface FrameRate {
  /** Decimal value, for display and for a coarse equality check. */
  value: number;
  /** Rational numerator, e.g. 30000. */
  numerator: number;
  /** Rational denominator, e.g. 1001. */
  denominator: number;
  /** Timecode counting base — the frame label's rollover point. */
  nominal: number;
  /**
   * Frames skipped at each minute boundary (except every 10th minute).
   *
   * 0 means non-drop-frame, rendered with a `:` before the frames. 2 is the
   * 29.97 drop-frame convention, 4 the 59.94 one, and both render with `;`.
   */
  dropFrames: number;
}

/** Fractional rates keyed by their conventional decimal label. */
const FRACTIONAL_RATES: ReadonlyArray<{ labels: number[]; numerator: number; nominal: number }> = [
  { labels: [23.98, 23.976], numerator: 24000, nominal: 24 },
  { labels: [29.97], numerator: 30000, nominal: 30 },
  { labels: [47.95, 47.952], numerator: 48000, nominal: 48 },
  { labels: [59.94], numerator: 60000, nominal: 60 },
  { labels: [119.88], numerator: 120000, nominal: 120 },
];

/** How close a reported decimal must be to a known label to be treated as it. */
const LABEL_TOLERANCE = 0.02;

/**
 * Build a {@link FrameRate} from the decimal fps a probe reports.
 *
 * Returns `undefined` for a missing or non-positive rate rather than defaulting,
 * because a default rate is a silent lie: the page that read
 * `typeMetadata?.frameRate ?? 25` rendered `HH:MM:SS:FF` at 25 fps on 29.97 fps
 * media, so its frame numbers disagreed with the source and its frame stepping
 * moved 40 ms instead of 33.4 ms. A caller with no rate must fall back to a
 * format that needs none, not to a guessed rate.
 *
 * DROP-FRAME IS THE DEFAULT AT FRACTIONAL NTSC RATES, and that was decided by
 * measurement rather than by preference.
 *
 * The first version of this defaulted to non-drop-frame on the reasoning that
 * nothing in the extracted metadata says which a source is, so the safer choice
 * was the one that does not renumber. Validating against the deployed player
 * refuted it: Omakase, given the same 29.97 rate, renders the moment at
 * 1425.694 s as `00:23:45;20` — drop-frame, semicolon and all. A card reading
 * `00:23:44:08` beside a player reading `00:23:45;20` is the same instant
 * described two ways, which is worse than either convention on its own.
 *
 * So the player is the reference, and this follows it. (The arithmetic here was
 * written before that check and reproduces `00:23:45;20` exactly, which is two
 * independent implementations agreeing on the ST 12-1 correction.) A caller that
 * knows its source is non-drop-frame passes `dropFrame: false`.
 */
export function frameRateFromFps(
  fps: number | string | null | undefined,
  options: { dropFrame?: boolean } = {}
): FrameRate | undefined {
  const value = typeof fps === 'string' ? Number.parseFloat(fps) : fps;
  if (value == null || !Number.isFinite(value) || value <= 0) return undefined;

  const fractional = FRACTIONAL_RATES.find((entry) =>
    entry.labels.some((label) => Math.abs(value - label) < LABEL_TOLERANCE)
  );

  if (fractional) {
    // 23.976 and 47.952 are fractional but have NO drop-frame convention — there
    // is no ST 12-1 correction defined for them, and inventing one would renumber
    // against nothing. Only the 30- and 60-family rates drop.
    const dropEligible = fractional.nominal === 30 || fractional.nominal === 60;
    const dropFrame = options.dropFrame ?? dropEligible;
    return {
      value: fractional.numerator / 1001,
      numerator: fractional.numerator,
      denominator: 1001,
      nominal: fractional.nominal,
      dropFrames: dropFrame && dropEligible ? (fractional.nominal >= 60 ? 4 : 2) : 0,
    };
  }

  // An integer-ish rate. Rounded for the counting base because a timecode label
  // has no fractional frames; the rational keeps the reported precision. An
  // integer rate never drops: its labels already track wall clock exactly.
  const nominal = Math.round(value);
  return {
    value,
    numerator: Math.round(value * 1000),
    denominator: 1000,
    nominal: nominal > 0 ? nominal : 1,
    dropFrames: 0,
  };
}

/**
 * Zero-based frame index at a position in milliseconds.
 *
 * FLOORS, deliberately. This labels an IN POINT: a moment starting at 16636 ms
 * is inside frame 498, and rounding up to 499 would name a frame the moment has
 * not reached — the same reason {@link formatTimecode} truncates.
 */
export function msToFrame(ms: number, rate: FrameRate): number {
  return Math.floor((ms / 1000) * (rate.numerator / rate.denominator));
}

/** Milliseconds at the START of a frame index — the inverse of {@link msToFrame}. */
export function frameToMs(frame: number, rate: FrameRate): number {
  return (frame * rate.denominator * 1000) / rate.numerator;
}

function pad(value: number, width = 2): string {
  return String(Math.abs(value)).padStart(width, '0');
}

/**
 * Frame index → SMPTE timecode string.
 *
 * Non-drop-frame counts straight up in `nominal` frames per labelled second, so
 * the label drifts from wall clock on a fractional rate. Drop-frame renumbers
 * instead: it skips `dropFrames` labels at every minute boundary except every
 * tenth, which is the SMPTE ST 12-1 correction that keeps an hour of timecode
 * within a frame of an hour of real time. The renumbering is applied to the
 * frame COUNT before splitting it, which is why this cannot be a simple divmod.
 */
export function frameToSmpte(frame: number, rate: FrameRate): string {
  const { nominal, dropFrames } = rate;
  const separator = dropFrames > 0 ? ';' : ':';
  let counted = frame;

  if (dropFrames > 0) {
    const framesPerMinute = nominal * 60;
    const framesPerTenMinutes = framesPerMinute * 10 - dropFrames * 9;
    const tenMinuteBlocks = Math.floor(frame / framesPerTenMinutes);
    const remainder = frame % framesPerTenMinutes;
    counted += dropFrames * 9 * tenMinuteBlocks;
    if (remainder >= dropFrames) {
      counted += dropFrames * Math.floor((remainder - dropFrames) / (framesPerMinute - dropFrames));
    }
  }

  const frames = counted % nominal;
  const totalSeconds = Math.floor(counted / nominal);
  const seconds = totalSeconds % 60;
  const minutes = Math.floor(totalSeconds / 60) % 60;
  const hours = Math.floor(totalSeconds / 3600) % 24;

  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}${separator}${pad(frames)}`;
}

/**
 * SMPTE timecode string → frame count. The inverse of {@link frameToSmpte}.
 *
 * Accepts either separator and both `HH:MM:SS:FF` and `HH:MM:SS;FF`; the mode is
 * taken from `rate`, not from the separator, because the rate is the thing that
 * actually determines the numbering. Returns `undefined` for anything
 * unparseable rather than a plausible-looking zero.
 */
export function smpteToFrame(timecode: string, rate: FrameRate): number | undefined {
  const match = /^(\d{1,2}):(\d{2}):(\d{2})[:;](\d{2})$/.exec(timecode.trim());
  if (!match) return undefined;
  const [, hh, mm, ss, ff] = match;
  const hours = Number(hh);
  const minutes = Number(mm);
  const seconds = Number(ss);
  const frames = Number(ff);
  if (minutes > 59 || seconds > 59 || frames >= rate.nominal) return undefined;

  const { nominal, dropFrames } = rate;
  const labelled = nominal * 3600 * hours + nominal * 60 * minutes + nominal * seconds + frames;
  if (dropFrames === 0) return labelled;

  // Remove the labels drop-frame skipped: `dropFrames` at every minute except
  // every tenth.
  const totalMinutes = 60 * hours + minutes;
  return labelled - dropFrames * (totalMinutes - Math.floor(totalMinutes / 10));
}

/**
 * Milliseconds → SMPTE timecode at `rate`.
 *
 * `ffomFrames` offsets the output so position 0 reads as the media's first frame
 * of media rather than `00:00:00:00`, mirroring Omakase's `ffomTimecodeModel`. A
 * master that starts at 10:00:00:00 is the normal case in broadcast, and without
 * the offset every timecode this app shows disagrees with every timecode the
 * source, the editor and the QC report show.
 *
 * The offset is in FRAMES, not milliseconds, and that distinction is load-bearing:
 * a non-drop-frame label drifts from wall clock, so adding ten hours of
 * MILLISECONDS to a 29.97 position yields `09:59:40:19`, not `10:00:00:00`. FFOM
 * names a position in label space, so it has to be applied in label space. Use
 * {@link smpteToFrame} to turn a start timecode into this value.
 */
export function formatSmpteTimecode(
  ms: number | null | undefined,
  rate: FrameRate,
  options: { ffomFrames?: number } = {}
): string {
  const safe = ms == null || !Number.isFinite(ms) || ms < 0 ? 0 : ms;
  return frameToSmpte(msToFrame(safe, rate) + (options.ffomFrames ?? 0), rate);
}

/**
 * Milliseconds → `HH:MM:SS.mmm` (Omakase `MEDIA_TIME`).
 *
 * Truncates for the same reason as everything else here: it names a position,
 * and rounding 16636.9 up to `.637` would point past the sample it labels.
 */
export function formatMediaTime(ms: number | null | undefined): string {
  const safe = ms == null || !Number.isFinite(ms) || ms < 0 ? 0 : Math.floor(ms);
  const millis = safe % 1000;
  const totalSeconds = Math.floor(safe / 1000);
  const seconds = totalSeconds % 60;
  const minutes = Math.floor(totalSeconds / 60) % 60;
  const hours = Math.floor(totalSeconds / 3600);
  return `${pad(hours)}:${pad(minutes)}:${pad(seconds)}.${pad(millis, 3)}`;
}

/**
 * The one entry point a UI should call: format a position the way this asset's
 * timebase actually works.
 *
 * Falls back to media time whenever a frame rate is unavailable — including for
 * video whose rate was never extracted — because `HH:MM:SS.mmm` is true at any
 * rate, while `HH:MM:SS:FF` at a guessed rate is wrong at every frame.
 */
export function formatMediaPosition(
  ms: number | null | undefined,
  rate: FrameRate | undefined,
  options: { ffomFrames?: number } = {}
): string {
  return rate ? formatSmpteTimecode(ms, rate, options) : formatMediaTime(ms);
}
