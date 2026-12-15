/**
 * Client-side check of an image chosen for an upload cover. The server decides again (it reads
 * the bytes), so this only spares the user a failed request: bitmap type, at most 2 MiB, 200 to
 * 4096 pixels on each side. SVG is refused on purpose, it is a document that can carry script.
 */

export const COVER_ACCEPTED_TYPES = [
  'image/jpeg',
  'image/png',
  'image/webp',
  'image/avif',
] as const;
export const COVER_MAX_BYTES = 2 * 1024 * 1024;
export const COVER_MIN_EDGE_PX = 200;
export const COVER_MAX_EDGE_PX = 4096;

export type CoverImageProblem = 'TYPE' | 'SIZE' | 'DIMENSIONS' | 'UNREADABLE';

export type CoverImageCheck =
  | { ok: true; imageBase64: string; width: number; height: number; sizeBytes: number }
  | { ok: false; problem: CoverImageProblem };

export interface DecodedSize {
  width: number;
  height: number;
}

/** Reads the pixel size of an image file; replaceable in tests (jsdom decodes nothing). */
export type DecodeSize = (file: Blob) => Promise<DecodedSize>;

export const decodeWithBitmap: DecodeSize = async (file) => {
  const bitmap = await createImageBitmap(file);
  try {
    return { width: bitmap.width, height: bitmap.height };
  } finally {
    bitmap.close();
  }
};

/** The base64 payload of a file, without a `data:` prefix. */
export function readBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(reader.error ?? new Error('read failed'));
    reader.onload = () => {
      const text = String(reader.result ?? '');
      resolve(text.slice(text.indexOf(',') + 1));
    };
    reader.readAsDataURL(file);
  });
}

export async function inspectCoverImage(
  file: File,
  decode: DecodeSize = decodeWithBitmap
): Promise<CoverImageCheck> {
  if (!(COVER_ACCEPTED_TYPES as readonly string[]).includes(file.type)) {
    return { ok: false, problem: 'TYPE' };
  }
  if (file.size > COVER_MAX_BYTES) return { ok: false, problem: 'SIZE' };
  let size: DecodedSize;
  try {
    size = await decode(file);
  } catch {
    return { ok: false, problem: 'UNREADABLE' };
  }
  const { width, height } = size;
  if (Math.min(width, height) < COVER_MIN_EDGE_PX || Math.max(width, height) > COVER_MAX_EDGE_PX) {
    return { ok: false, problem: 'DIMENSIONS' };
  }
  try {
    return { ok: true, imageBase64: await readBase64(file), width, height, sizeBytes: file.size };
  } catch {
    return { ok: false, problem: 'UNREADABLE' };
  }
}
