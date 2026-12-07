/**
 * Content-type guessing for artifact names.
 *
 * A port of `guess_content_type` in the Python middleware's decorator — one
 * contract, two runtimes. The overrides table is duplicated deliberately and
 * MUST stay identical: the two runtimes are pinned against each other by
 * `content_type_parity.test.mjs`, which parses the Python table and compares.
 *
 * The content type matters more than it looks. It is what lets the step
 * inspector pick a viewer by what an artifact actually IS, rather than
 * guessing from a filename extension at read time. Writing everything as
 * `application/octet-stream` made every generated image/audio/video artifact
 * unclassifiable downstream.
 *
 * Node has no `mimetypes` table, so the overrides here are the whole table
 * plus a small set of common web types. Anything unknown falls back to
 * `application/octet-stream` — honest "unknown binary" rather than a
 * mislabel.
 */

/** Media types the stdlib misses or maps unhelpfully for media work. */
const CONTENT_TYPE_OVERRIDES: ReadonlyArray<readonly [string, string]> = [
    [".json", "application/json"],
    [".jsonl", "application/x-ndjson"],
    [".m4v", "video/mp4"],
    [".mkv", "video/x-matroska"],
    [".webm", "video/webm"],
    [".mov", "video/quicktime"],
    [".m4a", "audio/mp4"],
    [".flac", "audio/flac"],
    [".opus", "audio/opus"],
    [".webp", "image/webp"],
    [".avif", "image/avif"],
    [".heic", "image/heic"],
    [".exr", "image/x-exr"],
    [".dpx", "image/x-dpx"],
    [".vtt", "text/vtt"],
    [".srt", "application/x-subrip"],
    [".glb", "model/gltf-binary"],
    [".gltf", "model/gltf+json"],
    // Deep-Zoom descriptor written by the image tiling node — an XML document
    // a viewer opens to discover the pyramid.
    [".dzi", "application/xml"],
];

/**
 * The types Python's `mimetypes` resolves and this runtime must match.
 *
 * Kept separate from the overrides so the parity test can compare the
 * override table field-for-field against the Python source without this
 * runtime-specific fallback set polluting the comparison.
 */
const STDLIB_EQUIVALENTS: ReadonlyArray<readonly [string, string]> = [
    [".jpg", "image/jpeg"],
    [".jpeg", "image/jpeg"],
    [".png", "image/png"],
    [".gif", "image/gif"],
    [".bmp", "image/bmp"],
    [".tif", "image/tiff"],
    [".tiff", "image/tiff"],
    [".svg", "image/svg+xml"],
    [".ico", "image/vnd.microsoft.icon"],
    [".mp4", "video/mp4"],
    [".mpeg", "video/mpeg"],
    [".mp3", "audio/mpeg"],
    [".wav", "audio/x-wav"],
    [".ogg", "audio/ogg"],
    [".aac", "audio/aac"],
    [".txt", "text/plain"],
    [".csv", "text/csv"],
    [".html", "text/html"],
    [".css", "text/css"],
    [".js", "text/javascript"],
    [".xml", "text/xml"],
    [".pdf", "application/pdf"],
    [".zip", "application/zip"],
    [".gz", "application/gzip"],
    [".tar", "application/x-tar"],
    [".obj", "model/obj"],
];

/** Longest suffix first, so `.tar.gz`-style compound names cannot mismatch. */
const TABLE: ReadonlyArray<readonly [string, string]> = [
    ...CONTENT_TYPE_OVERRIDES,
    ...STDLIB_EQUIVALENTS,
].sort((a, b) => b[0].length - a[0].length);

/** The override table, exposed for the cross-runtime parity test. */
export const contentTypeOverrides: Readonly<Record<string, string>> = Object.freeze(
    Object.fromEntries(CONTENT_TYPE_OVERRIDES),
);

/** Fallback for an unrecognised suffix — honest "unknown binary". */
export const DEFAULT_CONTENT_TYPE = "application/octet-stream";

/**
 * Best-effort content type for an artifact name.
 *
 * Falls back to `application/octet-stream` rather than mislabelling.
 */
export function guessContentType(name: string): string {
    const lowered = String(name ?? "").toLowerCase();
    for (const [suffix, contentType] of TABLE) {
        if (lowered.endsWith(suffix)) return contentType;
    }
    return DEFAULT_CONTENT_TYPE;
}
