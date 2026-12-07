/**
 * WebVTT thumbnail-track parsing: which frame exists at a given position.
 *
 * WHY A SEGMENT CAN HAVE A POSTER AT ALL
 * A moment has no image of its own, which is why the row it replaced was
 * text-only. But a pipeline-transcoded video carries a `still/filmstrip`
 * representation — a WebVTT index whose cues each name one JPEG. On the corpus
 * asset that is 1433 cues at one-second intervals, so a frame already exists
 * within a second of any moment in the file. No new pipeline output, no reindex.
 *
 * THE FRAME SHOWN AND THE TIME SHOWN HAVE TO AGREE
 * The cues are 1 s apart; a segment can start at 16.636 s. So the poster is
 * never exactly the segment's first frame, and a card that shows one time while
 * displaying a frame from another moment is lying quietly. {@link cueAt} returns
 * the cue it chose INCLUDING that cue's own start time, so a caller can label
 * what it actually rendered.
 *
 * NEAREST CUE, NOT CONTAINING CUE. Omakase's own `MarkerList` sets a row's
 * thumbnail to "the closest VTT cue based on the marker start time", and the
 * reason shows up on short segments: `"This is Northwind."` runs 1425.7→1426.4 s,
 * so the CONTAINING cue (1425) can be the previous shot entirely, while the
 * nearest cue (1426) is inside the moment. Following the library also means the
 * asset page and a search card pick the same frame for the same segment.
 */

/** One thumbnail cue: an interval and the image that represents it. */
export interface FilmstripCue {
  /** Cue start in milliseconds. */
  startMs: number;
  /** Cue end in milliseconds. */
  endMs: number;
  /** The cue payload — usually a bare filename, relative to the VTT's own URL. */
  target: string;
}

/** A parsed thumbnail track, plus the URL its relative targets resolve against. */
export interface Filmstrip {
  cues: FilmstripCue[];
  /** The VTT's own URL, kept so relative cue targets can be resolved. */
  baseUrl: string;
}

const TIMESTAMP = String.raw`(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{1,3})`;
const CUE_TIMING = new RegExp(String.raw`^${TIMESTAMP}\s*-->\s*${TIMESTAMP}`);

function timestampToMs(
  hours: string | undefined,
  minutes: string,
  seconds: string,
  fraction: string
): number {
  const millis = Number(fraction.padEnd(3, '0'));
  return (
    (hours ? Number(hours) * 3_600_000 : 0) +
    Number(minutes) * 60_000 +
    Number(seconds) * 1000 +
    millis
  );
}

/**
 * Parse a WebVTT thumbnail track.
 *
 * Hand-rolled rather than run through the browser's `TextTrack` machinery because
 * that needs a media element and gives cues asynchronously; this is a pure
 * function over text that a card can call during render. Tolerant by design — an
 * unparseable cue is skipped rather than failing the track, since a poster is an
 * enhancement and a broken one must not blank the card.
 *
 * Cue payloads are returned verbatim, including any `#xywh=` sprite fragment.
 * Media Lake's own filmstrip emits whole JPEGs, so no fragment is present today,
 * but stripping one here would silently point at a whole sprite sheet.
 */
export function parseFilmstripVtt(text: string, baseUrl: string): Filmstrip {
  const cues: FilmstripCue[] = [];
  const lines = text.split(/\r?\n/);

  for (let i = 0; i < lines.length; i += 1) {
    const timing = CUE_TIMING.exec(lines[i].trim());
    if (!timing) continue;
    const [, sh, sm, ss, sf, eh, em, es, ef] = timing;
    // The payload is the next non-blank line. A cue with no payload names no
    // image, so it is dropped rather than kept as an empty poster.
    let payload = '';
    for (let j = i + 1; j < lines.length; j += 1) {
      const candidate = lines[j].trim();
      if (candidate === '') break;
      payload = candidate;
      break;
    }
    if (!payload) continue;
    cues.push({
      startMs: timestampToMs(sh, sm, ss, sf),
      endMs: timestampToMs(eh, em, es, ef),
      target: payload,
    });
  }

  cues.sort((a, b) => a.startMs - b.startMs);
  return { cues, baseUrl };
}

/**
 * The cue whose START is nearest `positionMs`.
 *
 * Ties go to the EARLIER cue: at an exact midpoint the earlier frame is the one
 * the position has already reached, and showing a frame the media has not
 * reached yet reads as a mis-seek.
 *
 * Binary search rather than a scan because a feature-length filmstrip is ~1400
 * cues and a results page can hold dozens of cards, each resolving its own
 * position against the same track.
 */
export function cueAt(filmstrip: Filmstrip, positionMs: number): FilmstripCue | undefined {
  const { cues } = filmstrip;
  if (cues.length === 0) return undefined;

  let low = 0;
  let high = cues.length - 1;
  while (low < high) {
    const mid = (low + high) >> 1;
    if (cues[mid].startMs < positionMs) low = mid + 1;
    else high = mid;
  }

  const atOrAfter = cues[low];
  const before = low > 0 ? cues[low - 1] : undefined;
  if (!before) return atOrAfter;
  const distanceAfter = Math.abs(atOrAfter.startMs - positionMs);
  const distanceBefore = Math.abs(positionMs - before.startMs);
  return distanceBefore <= distanceAfter ? before : atOrAfter;
}

/**
 * Absolute URL for a cue's image.
 *
 * Cue targets in a WebVTT thumbnail track are relative to the VTT's own URL —
 * Media Lake's filmstrip emits bare filenames like `asset_frame_.0000016.jpg`
 * and serves them from the same prefix as `thumbnails.vtt`. Resolving against
 * anything else (the page origin, an API base) yields a 404 per card.
 */
export function cueImageUrl(filmstrip: Filmstrip, cue: FilmstripCue): string {
  try {
    return new URL(cue.target, new URL(filmstrip.baseUrl, window.location.href)).toString();
  } catch {
    return cue.target;
  }
}
