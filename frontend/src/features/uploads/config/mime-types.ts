/**
 * Extension → MIME resolution for files the browser cannot type itself.
 *
 * Browsers only populate `File.type` for formats they recognise, which excludes
 * essentially every professional media format: an `.exr`, `.dpx`, `.hdr`, `.tga`
 * or camera RAW file arrives with `type === ''`. That empty string then fails both
 * Uppy's `allowedFileTypes` restriction and the backend's `image/*` allow-list, so
 * the file could not be uploaded at all even though the pipeline can process it.
 *
 * The map mirrors the S3 connector's `EXTENSION_MAP` so a file uploaded through the
 * browser classifies the same way as the identical file discovered in a bucket.
 */

/** Extension (lowercase, no dot) → MIME type. */
export const EXTENSION_MIME_TYPES: Readonly<Record<string, string>> = {
  // HDR / scene-linear
  exr: 'image/x-exr',
  sxr: 'image/x-exr',
  hdr: 'image/vnd.radiance',
  rgbe: 'image/vnd.radiance',
  dpx: 'image/x-dpx',

  // JPEG 2000 family
  jp2: 'image/jp2',
  j2k: 'image/jp2',
  j2c: 'image/jp2',
  jpf: 'image/jpx',
  jpx: 'image/jpx',

  // Modern delivery
  jxl: 'image/jxl',
  avif: 'image/avif',
  avifs: 'image/avif-sequence',
  heic: 'image/heic',
  heif: 'image/heif',

  // Legacy / interchange raster
  tga: 'image/x-tga',
  dib: 'image/bmp',
  pcx: 'image/x-pcx',
  dds: 'image/vnd-ms.dds',
  sgi: 'image/sgi',
  ico: 'image/x-icon',
  qoi: 'image/qoi',
  ras: 'image/x-cmu-raster',
  xbm: 'image/x-xbitmap',
  xpm: 'image/x-xpixmap',
  jfif: 'image/jpeg',
  jpe: 'image/jpeg',
  apng: 'image/apng',
  // Self-contained raster images; the proxy node renders the flattened composite
  // Photoshop embeds. PSB is the large-document variant, decoded via psd-tools.
  psd: 'image/vnd.adobe.photoshop',
  psb: 'image/vnd.adobe.photoshop',

  // Netpbm
  pbm: 'image/x-portable-bitmap',
  pgm: 'image/x-portable-graymap',
  ppm: 'image/x-portable-pixmap',
  pnm: 'image/x-portable-anymap',
  pfm: 'image/x-portable-floatmap',

  // Camera RAW
  '3fr': 'image/x-hasselblad-3fr',
  arw: 'image/x-sony-arw',
  arq: 'image/x-sony-arq',
  bay: 'image/x-casio-bay',
  cap: 'image/x-phaseone-cap',
  cr2: 'image/x-canon-cr2',
  cr3: 'image/x-canon-cr3',
  crw: 'image/x-canon-crw',
  cs1: 'image/x-captureshop-cs1',
  dcr: 'image/x-kodak-dcr',
  dcs: 'image/x-kodak-dcs',
  dng: 'image/x-adobe-dng',
  drf: 'image/x-kodak-drf',
  eip: 'image/x-phaseone-eip',
  erf: 'image/x-epson-erf',
  fff: 'image/x-hasselblad-fff',
  gpr: 'image/x-gopro-gpr',
  iiq: 'image/x-phaseone-iiq',
  k25: 'image/x-kodak-k25',
  kc2: 'image/x-kodak-kc2',
  kdc: 'image/x-kodak-kdc',
  mdc: 'image/x-minolta-mdc',
  mef: 'image/x-mamiya-mef',
  mos: 'image/x-leaf-mos',
  mrw: 'image/x-minolta-mrw',
  nef: 'image/x-nikon-nef',
  nrw: 'image/x-nikon-nrw',
  orf: 'image/x-olympus-orf',
  pef: 'image/x-pentax-pef',
  pxn: 'image/x-logitech-pxn',
  qtk: 'image/x-apple-qtk',
  raf: 'image/x-fuji-raf',
  rdc: 'image/x-dfm-rdc',
  rw2: 'image/x-panasonic-rw2',
  rwl: 'image/x-leica-rwl',
  rwz: 'image/x-rawzor-rwz',
  sr2: 'image/x-sony-sr2',
  srf: 'image/x-sony-srf',
  srw: 'image/x-samsung-srw',
  sti: 'image/x-sinar-sti',
  x3f: 'image/x-sigma-x3f',
};

/** Uppy `allowedFileTypes` entries for the extensions above (each needs a dot). */
export const EXTENSION_FILE_TYPES: readonly string[] = Object.keys(EXTENSION_MIME_TYPES).map(
  (extension) => `.${extension}`
);

const GENERIC_TYPES = new Set(['', 'application/octet-stream', 'binary/octet-stream']);

/** Lowercase extension without the dot, or `''` when the name has none. */
export function fileExtension(fileName: string): string {
  const base = fileName.split('/').pop() ?? fileName;
  const index = base.lastIndexOf('.');
  if (index <= 0 || index === base.length - 1) return '';
  return base.slice(index + 1).toLowerCase();
}

/**
 * Resolve the MIME type to report for a file.
 *
 * Prefers the browser's own `type`, falling back to the extension map when the
 * browser could not determine one (or reported a generic binary type).
 */
export function resolveFileType(file: { name: string; type?: string }): string {
  const browserType = (file.type ?? '').trim().toLowerCase();
  if (!GENERIC_TYPES.has(browserType)) {
    return browserType;
  }
  return EXTENSION_MIME_TYPES[fileExtension(file.name)] ?? 'application/octet-stream';
}
