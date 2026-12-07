/**
 * MP4 container inspection for preview compatibility classification.
 *
 * The classifier is conservative: MSE sequence preview requires fragmented
 * MP4 (fMP4). Progressive MP4 plays fine in a <video> element but cannot be
 * appended raw to a SourceBuffer, so it is classified `requires-direct`.
 */

export interface Mp4Inspection {
  isMp4: boolean;
  fragmented: boolean;
  brands: string[];
  topLevelBoxes: string[];
}

function readType(bytes: Uint8Array, offset: number): string {
  return String.fromCharCode(
    bytes[offset]!,
    bytes[offset + 1]!,
    bytes[offset + 2]!,
    bytes[offset + 3]!
  );
}

function readUint32(bytes: Uint8Array, offset: number): number {
  return (
    ((bytes[offset]! << 24) |
      (bytes[offset + 1]! << 16) |
      (bytes[offset + 2]! << 8) |
      bytes[offset + 3]!) >>>
    0
  );
}

interface BoxHeader {
  type: string;
  size: number;
  headerSize: number;
}

function readBoxHeader(bytes: Uint8Array, offset: number): BoxHeader | undefined {
  if (offset + 8 > bytes.length) return undefined;
  let size = readUint32(bytes, offset);
  const type = readType(bytes, offset + 4);
  let headerSize = 8;
  if (size === 1) {
    if (offset + 16 > bytes.length) return undefined;
    // 64-bit largesize; JS numbers are fine for practical file sizes.
    size = readUint32(bytes, offset + 8) * 2 ** 32 + readUint32(bytes, offset + 12);
    headerSize = 16;
  } else if (size === 0) {
    size = bytes.length - offset; // box extends to end of data
  }
  if (size < headerSize) return undefined;
  return { type, size, headerSize };
}

/** Scan direct children of a box range for a child type. */
function hasChildBox(bytes: Uint8Array, start: number, end: number, childType: string): boolean {
  let offset = start;
  while (offset + 8 <= Math.min(end, bytes.length)) {
    const box = readBoxHeader(bytes, offset);
    if (!box) return false;
    if (box.type === childType) return true;
    offset += box.size;
  }
  return false;
}

/**
 * Inspect the leading bytes of an MP4 file (typically the first 64KB is
 * enough to see ftyp + moov headers or styp/moof for fragmented files).
 */
export function inspectMp4(bytes: Uint8Array): Mp4Inspection {
  const topLevelBoxes: string[] = [];
  const brands: string[] = [];
  let fragmented = false;
  let isMp4 = false;

  let offset = 0;
  while (offset + 8 <= bytes.length) {
    const box = readBoxHeader(bytes, offset);
    if (!box) break;
    topLevelBoxes.push(box.type);

    if (box.type === 'ftyp' || box.type === 'styp') {
      isMp4 = true;
      const end = Math.min(offset + box.size, bytes.length);
      for (let b = offset + box.headerSize; b + 4 <= end; b += 4) {
        const brand = readType(bytes, b);
        if (/^[a-zA-Z0-9 ]{4}$/.test(brand)) brands.push(brand.trim());
      }
    }
    if (box.type === 'moof' || box.type === 'styp' || box.type === 'sidx') fragmented = true;
    if (box.type === 'moov') {
      isMp4 = true;
      // moov > mvex signals fragmented movie even before any moof arrives.
      if (hasChildBox(bytes, offset + box.headerSize, offset + box.size, 'mvex')) fragmented = true;
    }
    offset += box.size;
  }

  if (brands.some((b) => ['iso5', 'iso6', 'msdh', 'msix', 'dash'].includes(b))) fragmented = true;
  return { isMp4, fragmented, brands, topLevelBoxes };
}

/**
 * Fetch the leading bytes of a media URL (Range request, with fallback).
 *
 * This is a raw media-byte read from a signed URL, not an API call — the Ky
 * API client is deliberately not used here.
 */
export async function fetchLeadingBytes(url: string, byteCount = 65_536): Promise<Uint8Array> {
  const response = await fetch(url, { headers: { Range: `bytes=0-${byteCount - 1}` } });
  if (!response.ok && response.status !== 206) {
    throw new Error(`Failed to fetch media head (${response.status})`);
  }
  const buffer = await response.arrayBuffer();
  return new Uint8Array(buffer.slice(0, byteCount));
}
