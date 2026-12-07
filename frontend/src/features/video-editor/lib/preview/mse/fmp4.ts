import type { PlaybackSegment } from './planner';

/** Read a big-endian uint32. */
function u32(bytes: Uint8Array, o: number): number {
  return ((bytes[o]! << 24) | (bytes[o + 1]! << 16) | (bytes[o + 2]! << 8) | bytes[o + 3]!) >>> 0;
}

function boxType(bytes: Uint8Array, o: number): string {
  return String.fromCharCode(bytes[o]!, bytes[o + 1]!, bytes[o + 2]!, bytes[o + 3]!);
}

interface Box {
  type: string;
  start: number;
  size: number;
  headerSize: number;
}

function* iterateBoxes(bytes: Uint8Array, start: number, end: number): Generator<Box> {
  let offset = start;
  while (offset + 8 <= end) {
    let size = u32(bytes, offset);
    const type = boxType(bytes, offset + 4);
    let headerSize = 8;
    if (size === 1 && offset + 16 <= end) {
      size = u32(bytes, offset + 8) * 2 ** 32 + u32(bytes, offset + 12);
      headerSize = 16;
    } else if (size === 0) {
      size = end - offset;
    }
    if (size < headerSize || offset + size > end) return;
    yield { type, start: offset, size, headerSize };
    offset += size;
  }
}

/**
 * Split a fragmented MP4 into its init segment (ftyp+moov) and media data
 * (everything from the first moof/styp/sidx onward).
 */
export function splitFmp4(bytes: Uint8Array): { init: Uint8Array; media: Uint8Array } {
  let mediaStart = -1;
  for (const box of iterateBoxes(bytes, 0, bytes.length)) {
    if (box.type === 'moof' || box.type === 'styp' || box.type === 'sidx') {
      mediaStart = box.start;
      break;
    }
  }
  if (mediaStart < 0) throw new Error('Not a fragmented MP4: no moof/styp/sidx found');
  return { init: bytes.slice(0, mediaStart), media: bytes.slice(mediaStart) };
}

function findBox(bytes: Uint8Array, start: number, end: number, path: string[]): Box | undefined {
  if (path.length === 0) return undefined;
  for (const box of iterateBoxes(bytes, start, end)) {
    if (box.type === path[0]) {
      if (path.length === 1) return box;
      return findBox(bytes, box.start + box.headerSize, box.start + box.size, path.slice(1));
    }
  }
  return undefined;
}

/**
 * Derive an MSE MIME string from the init segment's sample descriptions.
 * Best effort: falls back to common codec candidates when parsing fails.
 */
export function sniffMimeCodecs(initBytes: Uint8Array): string[] {
  const codecs: string[] = [];
  const moov = findBox(initBytes, 0, initBytes.length, ['moov']);
  if (moov) {
    // Walk every trak > mdia > minf > stbl > stsd.
    for (const trak of iterateBoxes(
      initBytes,
      moov.start + moov.headerSize,
      moov.start + moov.size
    )) {
      if (trak.type !== 'trak') continue;
      const stsd = findBox(initBytes, trak.start + trak.headerSize, trak.start + trak.size, [
        'mdia',
        'minf',
        'stbl',
        'stsd',
      ]);
      if (!stsd) continue;
      // stsd payload: version/flags (4) + entry_count (4), then sample entries.
      const entriesStart = stsd.start + stsd.headerSize + 8;
      for (const entry of iterateBoxes(initBytes, entriesStart, stsd.start + stsd.size)) {
        if (entry.type === 'avc1' || entry.type === 'avc3') {
          // Sample entry header is 78 bytes for video; avcC follows.
          const avcC = findInRange(
            initBytes,
            entry.start + entry.headerSize + 78,
            entry.start + entry.size,
            'avcC'
          );
          if (avcC) {
            const p = avcC.start + avcC.headerSize;
            const profile = initBytes[p + 1]!.toString(16).padStart(2, '0');
            const compat = initBytes[p + 2]!.toString(16).padStart(2, '0');
            const level = initBytes[p + 3]!.toString(16).padStart(2, '0');
            codecs.push(`avc1.${profile}${compat}${level}`);
          } else {
            codecs.push('avc1.42E01E');
          }
        } else if (entry.type === 'hvc1' || entry.type === 'hev1') {
          codecs.push('hvc1.1.6.L93.B0');
        } else if (entry.type === 'mp4a') {
          codecs.push('mp4a.40.2');
        }
      }
    }
  }
  if (codecs.length > 0) return [`video/mp4; codecs="${codecs.join(', ')}"`];
  // Parsing failed: try common candidates, most specific first.
  return [
    'video/mp4; codecs="avc1.64001f, mp4a.40.2"',
    'video/mp4; codecs="avc1.4d401f, mp4a.40.2"',
    'video/mp4; codecs="avc1.42E01E, mp4a.40.2"',
    'video/mp4; codecs="avc1.42E01E"',
  ];
}

function findInRange(bytes: Uint8Array, start: number, end: number, type: string): Box | undefined {
  for (const box of iterateBoxes(bytes, start, end)) {
    if (box.type === type) return box;
  }
  return undefined;
}

/**
 * SeekResolver: map a requested timeline seek into a playable position.
 * Seeking into a gap resolves to the next segment start (or sequence end).
 */
export function resolveSeekTarget(
  segments: PlaybackSegment[],
  timeMs: number,
  durationMs: number
): number {
  for (const s of segments) {
    if (timeMs >= s.timelineStartMs && timeMs < s.timelineEndMs) return timeMs;
  }
  for (const s of segments) {
    if (s.timelineStartMs > timeMs) return s.timelineStartMs;
  }
  return durationMs;
}
