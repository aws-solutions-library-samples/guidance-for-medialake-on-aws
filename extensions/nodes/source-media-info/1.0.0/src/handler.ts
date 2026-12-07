/**
 * Source Media Info node handler — TypeScript + MediaInfo (WASM).
 *
 * `video` is ONE object, the representation's picture
 * (`{{nodes.source_media_info.output.video.format}}`), never a list; a file with
 * several video streams counts them in `general.video_track_count`. Entries carry
 * `codec` (the codec table below), `track_id`, `stream_order`, `component_id` and the
 * fields of the shared technical shape; audio entries carry `default` and
 * `channels_detail` from DECLARED metadata only (positions from the channel layout,
 * content from the declared-content table, which `shared_utilities.media.declared_content`
 * also holds). Every component of the subject's `source/original` representation with
 * an S3 location is probed (at most 24): `video` comes from the first one with a video
 * track, `audio` and `text` are concatenated, each entry naming its component. A
 * refused promote is logged.
 *
 * The manifest declares `consumes.constraints.allowReceiving`. The middleware
 * resolves the declared subject BEFORE this handler runs, and without the constraint
 * it would refuse a `receiving` asset (SubjectUnresolved: absent), so the GetPart
 * path below would never be reached.
 *
 * Probes an asset whose upload is still in progress. A connector ingesting
 * from the first part of a multipart upload (an S3 connector with `partIngest`)
 * registers the asset `receiving` before the object exists, so HeadObject and
 * GetObject have nothing to read. The handler resolves with
 * `constraints.allowReceiving` and, for a `receiving` location, reads the upload's
 * FIRST PART with S3 GetPart instead. The result is marked
 * `partial_object: true` and is not written back to the asset: it describes the
 * bytes that had arrived, and a later full probe (after wait-for-ingest) is the
 * authoritative one.
 *
 * Extracts technical media info (container, video/audio/text tracks, codecs,
 * resolution, frame rate, duration, bit rate) from the ORIGINAL/source asset
 * that an ingest trigger (or any upstream node) is carrying.
 *
 * Efficiency: MediaInfo drives the reads via `analyzeData(size, readChunk)`.
 * `readChunk` performs ranged S3 `GetObject` requests, so only the byte ranges
 * MediaInfo actually needs are fetched — the container header at the front, plus
 * the trailer when the index/metadata lives at the end (e.g. non-fast-start MP4).
 * A configurable head cap, trailer toggle, and total-bytes budget guarantee the
 * whole object is never downloaded.
 *
 * Like `image-metadata-extract`, the TypeScript runtime has no `@node_handler`
 * decorator, so this handler re-implements the Node Execution Contract inline:
 *
 *   1. Parse the SFN event `{context}` for the execution identity.
 *   2. Read `input.json` from the execution prefix.
 *   3. Resolve the source S3 object (config override → upstream payload →
 *      canonical asset path) and the asset identity (asset_id/tenant_id).
 *   4. Run MediaInfo over ranged reads and build a structured tech-info payload.
 *   5. Write `output.json` + `metadata.json` (or `error.json`) under the
 *      execution prefix, every object stamped with `x-correlation-id`.
 *   6. Optionally publish a `media-lake.nodes` / `SourceMediaInfoExtracted`
 *      EventBridge event so the assets domain persists the info onto the asset.
 *   7. Return `{payload_uri, status, correlation_id}` to Step Functions.
 *
 * The MediaInfo WASM binary is base64-inlined (see `mediainfo-wasm.generated.ts`,
 * produced by `scripts/inline-wasm.mjs` at build time) and decoded to `/tmp` at
 * cold start, because the shared pipeline-node build bundles only `handler.js`.
 */

import {
    EventBridgeClient,
    PutEventsCommand,
} from "@aws-sdk/client-eventbridge";
// Only reads: HeadObject for the file size and ranged GetObject for the probe.
// Every WRITE goes through the middleware (ctx.s3 / the NodeOutput artifact
// map), which enforces the execution prefix and stamps the correlation id.
import { GetObjectCommand, HeadObjectCommand, S3Client } from "@aws-sdk/client-s3";
// The JavaScript SDK bundled here does not model S3 GetPart. Its wire shape is
// GetObject's plus three query parameters, so it is sent AS a GetObject with a build
// step that rewrites the query before signing; the SDK's own signer and credentials
// do the rest.
import { Buffer } from "node:buffer";
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import mediaInfoFactory, {
    type MediaInfo,
    type MediaInfoResult,
    type Track,
} from "mediainfo.js";

import {
    MEDIAINFO_WASM_BASE64,
    MEDIAINFO_WASM_FILENAME,
} from "./mediainfo-wasm.generated";

// Path B: bundled via relative import (esbuild includes it; layer not attached to node Lambdas)
import { AssetAccessor, PurposeForbidden } from "../../../../../layers/node-middleware-js/nodejs/node_middleware/assets";
import {
    nodeHandler,
    NodeContractError,
    parseS3Uri,
    v2BusArn,
    v2SystemMetadata,
    type NodeContext,
    type NodeInput,
} from "../../../../../layers/node-middleware-js/nodejs/node_middleware/index";

const s3 = new S3Client({});
const eventBridge = new EventBridgeClient({});

/** MediaInfo read granularity — bytes requested per `readChunk` call. */
const CHUNK_SIZE = 256 * 1024;

const EVENT_SOURCE = "media-lake.nodes";
const EVENT_DETAIL_TYPE = "SourceMediaInfoExtracted";

// ---------------------------------------------------------------------------
// Node Execution Contract types (mirrors image-metadata-extract).
// ---------------------------------------------------------------------------

/** Node configuration resolved from `ctx.config`. */
interface NodeConfig {
    sourceUri: string;
    maxHeadBytes: number;
    enableTrailerFetch: boolean;
    maxTotalBytes: number;
    writeBack: boolean;
    metadataNamespace: string;
    includeRaw: boolean;
    /** When true (default), promote the source_original rep by adding "original" + writing
     *  probed technical metadata onto it via PATCH /v1/assets/{id}/representations/{repId}.
     *  Skipped if ASSET_SERVICE_URL is unset or the asset_id is unknown. */
    promoteSourceOriginal: boolean;
}

// ---------------------------------------------------------------------------
// Config parsing
// ---------------------------------------------------------------------------

const asNumber = (value: unknown, fallback: number): number => {
    const n = typeof value === "number" ? value : Number(value);
    return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback;
};

const asBoolean = (value: unknown, fallback: boolean): boolean => {
    if (typeof value === "boolean") return value;
    if (value === "true") return true;
    if (value === "false") return false;
    return fallback;
};

const asString = (value: unknown, fallback: string): string =>
    typeof value === "string" && value.trim().length > 0 ? value.trim() : fallback;

export const parseConfig = (config: Record<string, unknown>): NodeConfig => ({
    sourceUri: asString(config.source_uri, ""),
    maxHeadBytes: asNumber(config.max_head_bytes, 4 * 1024 * 1024),
    enableTrailerFetch: asBoolean(config.enable_trailer_fetch, true),
    maxTotalBytes: asNumber(config.max_total_bytes, 16 * 1024 * 1024),
    writeBack: asBoolean(config.write_back, true),
    metadataNamespace: asString(config.metadata_namespace, "technical"),
    includeRaw: asBoolean(config.include_raw, false),
    promoteSourceOriginal: asBoolean(config.promote_source_original, true),
});

// ---------------------------------------------------------------------------
// Source + identity resolution
// ---------------------------------------------------------------------------

const asRecord = (value: unknown): Record<string, unknown> =>
    value && typeof value === "object" ? (value as Record<string, unknown>) : {};

/**
 * Resolve the asset identity (`asset_id` / `tenant_id`) from the input payload,
 * falling back to the execution `tenant_id` from the SFN context.
 */
export const resolveAssetIdentity = (
    input: Pick<NodeInput, "data">,
    context: { tenant_id?: string },
): { assetId: string | null; tenantId: string } => {
    const data = asRecord(input.data);
    const detail = asRecord(data.detail);
    const assetId =
        (detail.asset_id as string | undefined) ??
        (detail.assetId as string | undefined) ??
        (data.asset_id as string | undefined) ??
        (data.assetId as string | undefined) ??
        null;
    const tenantId =
        (detail.tenant_id as string | undefined) ??
        (data.tenant_id as string | undefined) ??
        context.tenant_id ??
        "";
    return { assetId, tenantId };
};

/** The purposes this node will probe, most preferred first. */
export const SOURCE_ACCEPTS = ["source/original"] as const;

/**
 * The explicitly CONFIGURED source URI, or null when the author did not set one.
 *
 * Config outranks the resolved subject, matching the sibling proxy nodes: an
 * author who names a URI is overriding the asset on purpose, and silently
 * preferring the subject would ignore them.
 */
export const resolveSourceUri = (config: NodeConfig): string | null => {
    if (!config.sourceUri) return null;
    if (!config.sourceUri.startsWith("s3://")) {
        throw new NodeContractError(
            `Configured source_uri must be an s3:// URI: ${config.sourceUri}`,
        );
    }
    return config.sourceUri;
};

/**
 * Resolve the run's SUBJECT to the S3 URI of its primary component.
 *
 * This is the only way this node finds bytes when no `source_uri` is configured.
 * It asks the Asset Service for a representation matching `SOURCE_ACCEPTS` and
 * takes the location the service reports.
 *
 * WHY NOT PROBE THE PAYLOAD OR DERIVE A KEY
 *
 * This function replaces a four-step guess: config, then whatever location-shaped
 * field the upstream payload happened to carry (`detail.uri`, `detail.location.uri`,
 * `s3_uri`, `bucket`+`key`), then a FABRICATED key —
 * `s3://$CONTENT_BUCKET/tenants/{tenant}/assets/{assetId}` — which is not where any
 * asset's bytes live. The connector's ObjectIngested envelope carries no location
 * field (deliberately: the envelope is a reference, not a location), so every
 * connector-triggered run fell through to the fabricated key and died on an S3 404
 * with `NotFound: UnknownError`, which names neither the bucket nor the reason.
 *
 * `assets.ts` calls payload-probing "the bug this refactor exists to remove" in its
 * own module docstring. A representation's location is the Asset Service's to know:
 * it is the only party that knows which representation is current, whether its bytes
 * are in cold storage, and whether the caller may read them. A guess cannot know any
 * of that and cannot report which part it got wrong.
 *
 * DI-friendly like `promoteWithAccessor`: the caller supplies the accessor so a unit
 * test can inject a fake without importing the layer.
 */
/** At most this many components are probed in one run. */
export const MAX_COMPONENTS = 24;

/** One file to probe and the component it is. */
export interface SourceFile {
    uri: string;
    componentId?: string;
}

/** The files to probe, and the upload they are the first part of while it is arriving. */
export interface SubjectSources {
    files: SourceFile[];
    /** Set when the location is `receiving`: the upload whose first part is readable. */
    uploadId: string | null;
}

export const resolveSubjectSources = async (
    accessor: Pick<AssetAccessor, "resolveSubject">,
    assetId: string,
): Promise<SubjectSources> => {
    const subject = await accessor.resolveSubject(assetId, {
        accepts: [...SOURCE_ACCEPTS],
        components: "all",
        // A `receiving` location (upload in progress) is resolvable only on request.
        constraints: { allowReceiving: true },
    });

    // An upload in progress has no object yet: only its first part can be read.
    const receiving = subject.components.find((c) => c.storageStatus === "receiving");
    if (receiving) {
        if (!receiving.uri || !receiving.uploadId) {
            throw new NodeContractError(
                `Subject asset ${assetId} is still being uploaded but its location ` +
                "records no upload id, so its arrived parts cannot be read.",
            );
        }
        return {
            files: [{ uri: receiving.uri, componentId: receiving.componentId || undefined }],
            uploadId: receiving.uploadId,
        };
    }

    // Every component with an S3 location, in the order the Asset Service lists them
    // (its role order). A single_file representation has one.
    const files = subject.components
        .filter((c) => typeof c.uri === "string" && c.uri.startsWith("s3://"))
        .slice(0, MAX_COMPONENTS)
        .map((c) => ({ uri: c.uri as string, componentId: c.componentId || undefined }));
    if (files.length === 0) {
        // Resolved a representation none of whose components reports an S3 location.
        // Distinct from "nothing matched" (SubjectUnresolved, raised by the accessor)
        // so the two are not diagnosed as one thing.
        throw new NodeContractError(
            `Subject asset ${assetId} resolved representation ` +
            `${subject.representationId} (${subject.purpose}) but none of its ` +
            "components reports an s3:// URI, so there are no bytes to probe.",
        );
    }
    return { files, uploadId: null };
};

// ---------------------------------------------------------------------------
// MediaInfo WASM bootstrap (cached across warm invocations)
// ---------------------------------------------------------------------------

let mediaInfoPromise: Promise<MediaInfo<"object">> | null = null;

const ensureWasmOnDisk = (): string => {
    const wasmPath = path.join("/tmp", MEDIAINFO_WASM_FILENAME);
    if (!MEDIAINFO_WASM_BASE64) {
        throw new Error(
            "MediaInfo WASM is not bundled (mediainfo-wasm.generated.ts is empty). " +
            "The 'inline-wasm' postinstall step must run during the build.",
        );
    }
    if (!fs.existsSync(wasmPath)) {
        fs.writeFileSync(wasmPath, Buffer.from(MEDIAINFO_WASM_BASE64, "base64"));
    }
    return wasmPath;
};

const getMediaInfo = (): Promise<MediaInfo<"object">> => {
    if (mediaInfoPromise === null) {
        const wasmPath = ensureWasmOnDisk();
        // Assign via a local so the return type narrows: TypeScript will not
        // narrow a module-level `let` across the assignment.
        const created = mediaInfoFactory({
            format: "object",
            full: false,
            chunkSize: CHUNK_SIZE,
            locateFile: () => wasmPath,
        });
        mediaInfoPromise = created;
        return created;
    }
    return mediaInfoPromise;
};

// ---------------------------------------------------------------------------
// Ranged S3 reader for MediaInfo
// ---------------------------------------------------------------------------

interface ReadStats {
    bytesRead: number;
    requestCount: number;
    truncated: boolean;
}

/** Fetch bytes [start, end] (inclusive) of the source. */
export type RangeFetcher = (start: number, end: number) => Promise<Uint8Array>;

interface RangedReader {
    readChunk: (size: number, offset: number) => Promise<Uint8Array>;
    stats: () => ReadStats;
}

const getRange = async (
    bucket: string,
    key: string,
    start: number,
    end: number,
): Promise<Uint8Array> => {
    const resp = await s3.send(
        new GetObjectCommand({
            Bucket: bucket,
            Key: key,
            Range: `bytes=${start}-${end}`,
        }),
    );
    return resp.Body!.transformToByteArray();
};

/**
 * The query rewrite that turns a GetObject into S3 GetPart:
 * `GET /{key}?part&uploadId={id}&partNumber={n}` with the same Range header.
 * Exported for the unit test.
 */
export const getPartQuery = (
    query: Record<string, string | string[] | null>,
    uploadId: string,
    partNumber: number,
): Record<string, string | string[] | null> => {
    const next: Record<string, string | string[] | null> = { ...query };
    delete next["x-id"]; // GetObject's operation marker; GetPart has none
    // "" not null: the SigV4 signer drops null-valued keys from the canonical query
    // while S3 canonicalizes the bare `part` subresource as `part=`, so a null `part`
    // is sent but not signed and fails with SignatureDoesNotMatch (observed live).
    next.part = "";
    next.uploadId = uploadId;
    next.partNumber = String(partNumber);
    return next;
};

/**
 * Read one range of an upload's part with S3 GetPart. Returns the bytes and the
 * part's total size (from `Content-Range: bytes a-b/TOTAL`).
 */
export const getPartRange = async (
    bucket: string,
    key: string,
    uploadId: string,
    start: number,
    end: number,
    partNumber = 1,
): Promise<{ bytes: Uint8Array; partSize: number | null }> => {
    const command = new GetObjectCommand({
        Bucket: bucket,
        Key: key,
        Range: `bytes=${start}-${end}`,
    });
    command.middlewareStack.add(
        (next) => async (args) => {
            const request = args.request as { query?: Record<string, string | string[] | null> };
            if (request && typeof request === "object") {
                request.query = getPartQuery(request.query ?? {}, uploadId, partNumber);
            }
            return next(args);
        },
        { step: "build", name: "medialakeGetPart" },
    );
    const resp = await s3.send(command);
    const bytes = await resp.Body!.transformToByteArray();
    const total = /\/(\d+)\s*$/.exec(resp.ContentRange ?? "");
    return { bytes, partSize: total ? Number(total[1]) : null };
};

/**
 * Build a `readChunk` function that fetches byte ranges from S3 on demand,
 * enforcing the head cap, trailer toggle, and total-bytes budget. Returning a
 * short/empty buffer signals end-of-data to MediaInfo, which then finalises
 * with whatever it has parsed so far.
 */
export const makeRangedReader = (
    bucket: string,
    key: string,
    fileSize: number,
    config: NodeConfig,
    fetchRange: RangeFetcher = (start, end) => getRange(bucket, key, start, end),
): RangedReader => {
    let bytesRead = 0;
    let requestCount = 0;
    let contiguousEnd = 0; // bytes [0, contiguousEnd) served as a contiguous head
    let truncated = false;

    const readChunk = async (
        size: number,
        offset: number,
    ): Promise<Uint8Array> => {
        if (offset >= fileSize) return new Uint8Array(0);
        if (bytesRead >= config.maxTotalBytes) {
            truncated = true;
            return new Uint8Array(0);
        }

        const isSequential = offset <= contiguousEnd;
        let end: number;
        if (isSequential) {
            if (offset >= config.maxHeadBytes) {
                truncated = true;
                return new Uint8Array(0);
            }
            end = Math.min(offset + size, config.maxHeadBytes, fileSize) - 1;
        } else {
            if (!config.enableTrailerFetch) {
                truncated = true;
                return new Uint8Array(0);
            }
            end = Math.min(offset + size, fileSize) - 1;
        }

        // Clamp to the remaining byte budget.
        const budgetRemaining = config.maxTotalBytes - bytesRead;
        end = Math.min(end, offset + budgetRemaining - 1);
        if (end < offset) {
            truncated = true;
            return new Uint8Array(0);
        }

        const bytes = await fetchRange(offset, end);
        bytesRead += bytes.length;
        requestCount += 1;
        if (isSequential) {
            contiguousEnd = Math.max(contiguousEnd, offset + bytes.length);
        }
        return bytes;
    };

    return {
        readChunk,
        stats: () => ({ bytesRead, requestCount, truncated }),
    };
};

// ---------------------------------------------------------------------------
// Tech-info shaping
// ---------------------------------------------------------------------------

const str = (t: Record<string, unknown>, key: string): string | undefined => {
    const v = t[key];
    return typeof v === "string" && v.length > 0 ? v : undefined;
};

const numField = (
    t: Record<string, unknown>,
    key: string,
): number | undefined => {
    const v = t[key];
    if (typeof v === "number" && Number.isFinite(v)) return v;
    if (typeof v === "string") {
        const n = Number(v);
        if (Number.isFinite(n)) return n;
    }
    return undefined;
};

/** Drop `undefined` values so the output JSON stays compact. */
const compact = <T extends Record<string, unknown>>(obj: T): T => {
    for (const k of Object.keys(obj)) {
        if (obj[k] === undefined) delete obj[k];
    }
    return obj;
};

const tracksByType = (result: MediaInfoResult): Record<string, Track[]> => {
    const groups: Record<string, Track[]> = {};
    for (const track of result.media?.track ?? []) {
        const type = asRecord(track)["@type"] as string;
        (groups[type] ??= []).push(track);
    }
    return groups;
};

/** An integer field (bit rates, sample rates, counts are whole numbers). */
const intField = (t: Record<string, unknown>, key: string): number | undefined => {
    const n = numField(t, key);
    return n === undefined ? undefined : Math.round(n);
};

/**
 * MediaInfo `Format` → the shared shape's `codec` (`type/subtype`). Anything not in
 * the table becomes `x-mediainfo/{format lower-cased, spaces as -}`.
 */
export const CODECS: Record<string, string> = {
    AVC: "video/h264",
    HEVC: "video/h265",
    AV1: "video/av1",
    VP9: "video/vp9",
    ProRes: "video/prores",
    DNxHD: "video/dnxhd",
    "VC-3": "video/dnxhd",
    "MPEG Video": "video/mpeg2",
    "JPEG 2000": "video/jpeg2000",
    AAC: "audio/aac",
    "MPEG Audio": "audio/mpeg",
    "AC-3": "audio/ac3",
    "E-AC-3": "audio/eac3",
    Opus: "audio/opus",
    PCM: "audio/pcm",
    FLAC: "audio/flac",
    "UTF-8": "text/srt",
    SubRip: "text/srt",
    WebVTT: "text/vtt",
    TTML: "application/ttml+xml",
    "Timed Text": "text/tx3g",
};

export const codecOf = (format: string | undefined): string | undefined => {
    if (!format) return undefined;
    const known = CODECS[format];
    if (known) return known;
    const subtype = format.toLowerCase().trim().replace(/\s+/g, "-").replace(/[^a-z0-9.+-]/g, "");
    return subtype ? `x-mediainfo/${subtype.slice(0, 64)}` : undefined;
};

/**
 * The declared-content table: a declared label (an MXF MCA label or a track title),
 * matched case-insensitively and exactly, names what a track holds. A copy of
 * `shared_utilities.media.declared_content.DECLARED_CONTENT`, pinned to it by the
 * parity test in `tests/test_declared_content_parity.py`. A position never sets content.
 */
export const DECLARED_CONTENT: Record<string, string> = {
    dialogue: "dialogue",
    dialog: "dialogue",
    dx: "dialogue",
    music: "music",
    mx: "music",
    effects: "effects",
    fx: "effects",
    sfx: "effects",
    mix: "mix",
    "full mix": "mix",
    "complete mix": "mix",
    commentary: "commentary",
    "audio description": "description",
    description: "description",
    ad: "description",
};

export const declaredContent = (value: unknown): string | undefined =>
    typeof value === "string"
        ? DECLARED_CONTENT[value.split(/\s+/).filter(Boolean).join(" ").toLowerCase()]
        : undefined;

const POSITION = /^[A-Za-z0-9]{1,8}$/;

/** Channel positions from `ChannelLayout` (else `ChannelPositions`), one per channel. */
const positionsOf = (a: Record<string, unknown>): string[] => {
    for (const key of ["ChannelLayout", "ChannelPositions"]) {
        const raw = str(a, key);
        if (!raw) continue;
        const tokens = raw.split(/\s+/).filter(Boolean);
        if (tokens.length > 0 && tokens.every((t) => POSITION.test(t))) return tokens;
    }
    return [];
};

/**
 * `channels_detail`: one item per channel, `content_source: declared`, from what the
 * file declares — positions from the layout, a label from the track's MCA label or
 * title, and content only when that label is in the declared-content table (a
 * track-level label applies to every channel of the track). Absent when nothing is
 * declared.
 */
export const channelsDetail = (a: Record<string, unknown>): Array<Record<string, unknown>> | undefined => {
    const channels = intField(a, "Channels");
    const positions = positionsOf(a);
    const label = str(a, "MCA_Title") ?? str(a, "Title");
    const content = declaredContent(label);
    const count = Math.min(channels ?? positions.length, 64);
    if (count <= 0 || (positions.length === 0 && !content)) return undefined;
    const items: Array<Record<string, unknown>> = [];
    for (let index = 0; index < count; index += 1) {
        items.push(
            compact({
                index,
                position: positions[index],
                label: content && label ? label.slice(0, 64) : undefined,
                content,
                content_source: "declared",
            }),
        );
    }
    return items;
};

/** `StreamOrder` when MediaInfo reports a plain integer (A4). */
const streamOrder = (t: Record<string, unknown>): number | undefined => {
    const raw = t.StreamOrder;
    const text = typeof raw === "number" ? String(raw) : typeof raw === "string" ? raw : "";
    return /^\d{1,4}$/.test(text) ? Number(text) : undefined;
};

const trackId = (t: Record<string, unknown>): string | undefined => {
    const raw = t.ID;
    const text = typeof raw === "number" ? String(raw) : typeof raw === "string" ? raw.trim() : "";
    return text ? text.slice(0, 256) : undefined;
};

const LANGUAGE = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,4}$/;
const language = (t: Record<string, unknown>): string | undefined => {
    const value = str(t, "Language");
    return value && LANGUAGE.test(value) ? value : undefined;
};

const buildGeneral = (
    t: Record<string, unknown> | undefined,
    counts: { video: number; audio: number; text: number },
): Record<string, unknown> => {
    const g = t ?? {};
    return compact({
        format: str(g, "Format"),
        format_profile: str(g, "Format_Profile"),
        format_version: str(g, "Format_Version"),
        codec_id: str(g, "CodecID"),
        file_extension: str(g, "FileExtension"),
        file_size_bytes: numField(g, "FileSize"),
        duration_seconds: numField(g, "Duration"),
        overall_bit_rate: numField(g, "OverallBitRate"),
        overall_bit_rate_mode: str(g, "OverallBitRate_Mode"),
        avg_bit_rate: intField(g, "OverallBitRate"),
        max_bit_rate: intField(g, "OverallBitRate_Maximum"),
        frame_rate: numField(g, "FrameRate"),
        frame_count: numField(g, "FrameCount"),
        stream_size_bytes: numField(g, "StreamSize"),
        encoded_date: str(g, "Encoded_Date"),
        title: str(g, "Title"),
        video_track_count: counts.video,
        audio_track_count: counts.audio,
        text_track_count: counts.text,
    });
};

const rational = (v: Record<string, unknown>): Record<string, number> | undefined => {
    const numerator = intField(v, "FrameRate_Num");
    const denominator = intField(v, "FrameRate_Den");
    return numerator && numerator > 0
        ? { numerator, denominator: denominator && denominator > 0 ? denominator : 1 }
        : undefined;
};

export const buildVideo = (t: Track, componentId?: string): Record<string, unknown> => {
    const v = asRecord(t);
    return compact({
        format: str(v, "Format"),
        codec: codecOf(str(v, "Format")),
        format_profile: str(v, "Format_Profile"),
        codec_id: str(v, "CodecID"),
        track_id: trackId(v),
        stream_order: streamOrder(v),
        component_id: componentId,
        width: intField(v, "Width"),
        height: intField(v, "Height"),
        display_aspect_ratio: str(v, "DisplayAspectRatio"),
        pixel_aspect_ratio: str(v, "PixelAspectRatio"),
        frame_rate: numField(v, "FrameRate"),
        frame_rate_rational: rational(v),
        frame_rate_mode: str(v, "FrameRate_Mode"),
        frame_count: numField(v, "FrameCount"),
        scan_type: str(v, "ScanType"),
        bit_rate: intField(v, "BitRate"),
        max_bit_rate: intField(v, "BitRate_Maximum"),
        bit_rate_mode: str(v, "BitRate_Mode"),
        bit_depth: intField(v, "BitDepth"),
        color_space: str(v, "ColorSpace"),
        transfer_characteristics: str(v, "transfer_characteristics"),
        chroma_subsampling: str(v, "ChromaSubsampling"),
        hdr_format: str(v, "HDR_Format"),
        rotation: str(v, "Rotation"),
        language: language(v),
        duration_seconds: numField(v, "Duration"),
    });
};

export const buildAudio = (t: Track, componentId?: string): Record<string, unknown> => {
    const a = asRecord(t);
    const flag = str(a, "Default");
    return compact({
        format: str(a, "Format"),
        codec: codecOf(str(a, "Format")),
        format_profile: str(a, "Format_Profile"),
        codec_id: str(a, "CodecID"),
        track_id: trackId(a),
        stream_order: streamOrder(a),
        component_id: componentId,
        default: flag === "Yes" ? true : flag === "No" ? false : undefined,
        channels: intField(a, "Channels"),
        channel_layout: str(a, "ChannelLayout"),
        channels_detail: channelsDetail(a),
        sampling_rate: intField(a, "SamplingRate"),
        bit_rate: intField(a, "BitRate"),
        max_bit_rate: intField(a, "BitRate_Maximum"),
        bit_rate_mode: str(a, "BitRate_Mode"),
        bit_depth: intField(a, "BitDepth"),
        language: language(a),
        title: str(a, "Title"),
        duration_seconds: numField(a, "Duration"),
    });
};

export const buildText = (t: Track, componentId?: string): Record<string, unknown> => {
    const x = asRecord(t);
    return compact({
        format: str(x, "Format"),
        codec: codecOf(str(x, "Format")),
        codec_id: str(x, "CodecID"),
        track_id: trackId(x),
        stream_order: streamOrder(x),
        component_id: componentId,
        language: language(x),
        title: str(x, "Title"),
    });
};

/** One probed file: a component of the subject's representation, or a configured URI. */
export interface Probe {
    result: MediaInfoResult;
    sourceUri: string;
    fileSize: number;
    stats: ReadStats;
    /** The component of the representation it was read from (absent for source_uri). */
    componentId?: string;
}

/**
 * Build the curated, JSON-safe technical-info payload from the probes, in component
 * order: `general` from the first, `video` (one object) from the first probe with a
 * video track, `audio` and `text` concatenated, the track counts summed.
 */
export const buildTechnicalInfo = (
    probes: Probe[],
    extras: { includeRaw: boolean },
): Record<string, unknown> => {
    if (probes.length === 0) {
        throw new NodeContractError("No component was probed");
    }
    const first = probes[0];
    let video: Record<string, unknown> | undefined;
    const audio: Array<Record<string, unknown>> = [];
    const text: Array<Record<string, unknown>> = [];
    const counts = { video: 0, audio: 0, text: 0 };
    let general: Record<string, unknown> | undefined;
    for (const probe of probes) {
        const groups = tracksByType(probe.result);
        general ??= groups.General?.[0] ? asRecord(groups.General[0]) : undefined;
        const videos = groups.Video ?? [];
        counts.video += videos.length;
        if (!video && videos.length > 0) video = buildVideo(videos[0], probe.componentId);
        for (const track of groups.Audio ?? []) audio.push(buildAudio(track, probe.componentId));
        for (const track of groups.Text ?? []) text.push(buildText(track, probe.componentId));
        counts.audio += (groups.Audio ?? []).length;
        counts.text += (groups.Text ?? []).length;
    }
    const creatingLibrary = asRecord(asRecord(first.result).creatingLibrary);
    const total = (pick: (p: Probe) => number): number =>
        probes.reduce((sum, p) => sum + pick(p), 0);

    const info: Record<string, unknown> = {
        source_uri: first.sourceUri,
        analyzed_at: new Date().toISOString(),
        file_size_bytes: total((p) => p.fileSize),
        bytes_read: total((p) => p.stats.bytesRead),
        s3_range_requests: total((p) => p.stats.requestCount),
        partial_read: probes.some((p) => p.stats.truncated),
        components_probed: probes.length,
        mediainfo_version:
            creatingLibrary && typeof creatingLibrary.version === "string"
                ? creatingLibrary.version
                : undefined,
        general: buildGeneral(general, counts),
        video,
        audio: audio.slice(0, 32),
        text: text.slice(0, 32),
    };

    if (extras.includeRaw) {
        info.raw = probes.length === 1 ? first.result.media : probes.map((p) => p.result.media);
    }

    return compact(info);
};

// ---------------------------------------------------------------------------
// Write-back event
// ---------------------------------------------------------------------------

const publishExtractedEvent = async (
    context: Pick<NodeContext, "pipeline_id" | "execution_id" | "node_id" | "instance_id">,
    config: NodeConfig,
    identity: { assetId: string | null; tenantId: string },
    sourceUri: string,
    technical: Record<string, unknown>,
    correlationId: string,
): Promise<boolean> => {
    const busName = process.env.EVENT_BUS_NAME;
    const busArn = v2BusArn();
    if ((!busName && !busArn) || !identity.assetId || !identity.tenantId) {
        return false;
    }
    const detail = {
        event_id: randomUUID(),
        timestamp: new Date().toISOString(),
        tenant_id: identity.tenantId,
        asset_id: identity.assetId,
        correlation_id: correlationId,
        namespace: config.metadataNamespace,
        technical,
        source_uri: sourceUri,
        pipeline_id: context.pipeline_id,
        execution_id: context.execution_id,
        node_id: context.node_id,
        instance_id: context.instance_id,
        performed_by: "system:source-media-info",
    };
    if (busArn) {
        // EventsV2 (EVENT_BUS_ARN): grouped by the run and deduplicated on the
        // event id, like every other middleware publish. A rejected entry throws,
        // as the classic call below does on a transport error.
        const { EventBridgeV2Client, PutEventsCommand: PutEventsV2Command } = await import(
            "@aws-sdk/client-eventbridgev2"
        );
        const response = await new EventBridgeV2Client({}).send(
            new PutEventsV2Command({
                EventBusArn: busArn,
                Entries: [
                    {
                        Source: EVENT_SOURCE,
                        DetailType: EVENT_DETAIL_TYPE,
                        Detail: JSON.stringify(detail),
                        SystemMetadata: await v2SystemMetadata(EVENT_SOURCE, EVENT_DETAIL_TYPE, detail),
                    },
                ],
            }),
        );
        const code = response.Entries?.[0]?.ErrorCode;
        if (code && code !== "DEDUPLICATED") {
            throw new Error(`${EVENT_DETAIL_TYPE} rejected by EventsV2: ${code}`);
        }
        return true;
    }
    await eventBridge.send(
        new PutEventsCommand({
            Entries: [
                {
                    Source: EVENT_SOURCE,
                    DetailType: EVENT_DETAIL_TYPE,
                    Detail: JSON.stringify(detail),
                    EventBusName: busName,
                },
            ],
        }),
    );
    return true;
};

// ---------------------------------------------------------------------------
// Source-rep promotion (adds "original" purpose + writes probed technical)
// ---------------------------------------------------------------------------

/**
 * Resolve the source_original representation for an asset and promote it by
 * adding the "original" purpose and writing the probed technical metadata.
 *
 * This is the DI-friendly entry point: the caller supplies a fully-configured
 * AssetAccessor (or any object with the same `resolveSubject` +
 * `reclassifyRepresentation` surface) so unit tests can inject a fake without
 * importing the layer.
 *
 * Returns true when the promote succeeds; false on any failure (best-effort —
 * the probe output is always written regardless of the result here).
 */
export const promoteWithAccessor = async (
    accessor: Pick<AssetAccessor, "resolveSubject" | "reclassifyRepresentation">,
    assetId: string,
    technical: Record<string, unknown>,
    logger?: { warn: (message: string, extra?: Record<string, unknown>) => void },
): Promise<boolean> => {
    let representationId: string | null = null;
    try {
        const subject = await accessor.resolveSubject(assetId, {
            accepts: ["source/original"],
        });
        representationId = subject.representationId || null;
        if (!subject.representationId) {
            return false;
        }
        await accessor.reclassifyRepresentation({
            assetId,
            representationId: subject.representationId,
            addPurposes: ["source/original"],
            technical,
        });
        return true;
    } catch (err) {
        // Best-effort by design: this promote enriches the source representation
        // with probe technical data, and the probe OUTPUT is written either way.
        // Every refusal is now a distinct typed error (SubjectUnresolved /
        // SubjectArchived / SubjectDenied) rather than an availability string, so
        // the previous "pending" guard is gone — they all land here.
        void (err as PurposeForbidden); // type-narrowing hint; not thrown
        // A refused promote is said, naming the asset, the representation and
        // the error, so a refused technical block is never invisible.
        logger?.warn("source-media-info: the source representation was not promoted", {
            asset_id: assetId,
            representation_id: representationId,
            error: err instanceof Error ? `${err.name}: ${err.message}`.slice(0, 500) : String(err),
        });
        return false;
    }
};

// ---------------------------------------------------------------------------
// Error classification
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Handler
// ---------------------------------------------------------------------------

export const handler = nodeHandler(async (ctx, inputs) => {
    {
        const config = parseConfig(ctx.config ?? {});

        // 1. Resolve identity + source object. (Input resolution — own
        //    input.json, then fan-in from upstream output.json — is the
        //    middleware's job.)
        const identity = resolveAssetIdentity(inputs, ctx);

        // The accessor is needed for BOTH source resolution and the optional
        // promote below, so build it once. The middleware has already resolved the
        // declared subject (with the manifest's constraints); this second resolve
        // reads the location's upload id, which `ctx.subject` does not surface here.
        const assetServiceUrl = process.env.ASSET_SERVICE_URL ?? "";
        const accessor =
            assetServiceUrl && identity.tenantId
                ? new AssetAccessor({
                      assetServiceUrl,
                      tenantId: identity.tenantId,
                      correlationId: ctx.correlation_id,
                  })
                : null;

        // Configured URI wins; otherwise resolve the run's subject by REFERENCE.
        const configured = resolveSourceUri(config);
        let files: SourceFile[];
        let uploadId: string | null = null;
        if (configured) {
            files = [{ uri: configured }];
        } else {
            if (!identity.assetId) {
                throw new NodeContractError(
                    "No source_uri configured and no asset id on the input, so there " +
                    "is no subject to resolve. This node probes the run's subject " +
                    "asset; it needs either an explicit source_uri or a subject.",
                );
            }
            if (!accessor) {
                throw new NodeContractError(
                    "No source_uri configured and the subject cannot be resolved: " +
                    `ASSET_SERVICE_URL is ${assetServiceUrl ? "set" : "unset"} and ` +
                    `tenant_id is ${identity.tenantId ? "set" : "unset"}. Both are ` +
                    "required to ask the Asset Service for the subject's location.",
                );
            }
            ({ files, uploadId } = await resolveSubjectSources(accessor, identity.assetId));
        }
        const partialObject = uploadId !== null;

        // 2. Each file: its size, then MediaInfo over ranged reads. A complete object:
        //    HeadObject. An upload in progress: the first part, whose size the first
        //    GetPart's Content-Range reports (that part is all there is).
        const mediainfo = await getMediaInfo();
        const probes: Probe[] = [];
        for (const file of files) {
            const { bucket: srcBucket, key: srcKey } = parseS3Uri(file.uri);
            let fileSize: number;
            let fetchRange: RangeFetcher | undefined;
            if (uploadId) {
                const id = uploadId;
                const first = await getPartRange(srcBucket, srcKey, id, 0, 0);
                fileSize = first.partSize ?? 0;
                fetchRange = async (start, end) =>
                    (await getPartRange(srcBucket, srcKey, id, start, end)).bytes;
                if (fileSize <= 0) {
                    throw new NodeContractError(
                        `First part of upload ${id} for ${file.uri} reports no size`,
                    );
                }
            } else {
                const head = await s3.send(
                    new HeadObjectCommand({ Bucket: srcBucket, Key: srcKey }),
                );
                fileSize = head.ContentLength ?? 0;
            }
            if (fileSize <= 0) {
                throw new NodeContractError(`Source object is empty or missing: ${file.uri}`);
            }
            const reader = makeRangedReader(srcBucket, srcKey, fileSize, config, fetchRange);
            let result: MediaInfoResult;
            try {
                result = await mediainfo.analyzeData(fileSize, reader.readChunk);
            } finally {
                // Reset so the cached instance is clean for the next file and invocation.
                try {
                    mediainfo.reset();
                } catch {
                    // ignore — a fresh instance has nothing to reset.
                }
            }
            probes.push({
                result,
                sourceUri: file.uri,
                fileSize,
                stats: reader.stats(),
                componentId: file.componentId,
            });
        }
        const sourceUri = probes[0].sourceUri;

        const technical = buildTechnicalInfo(probes, { includeRaw: config.includeRaw });
        if (partialObject) {
            // What MediaInfo saw is the first part only: file size, duration and
            // bit rate may be estimates or absent. Say so on the payload itself.
            technical.partial_object = true;
            technical.upload_id = uploadId;
            technical.available_bytes = probes[0].fileSize;
        }

        // 4. Optionally publish the write-back event.
        // Never for a partial object: the asset's technical metadata must describe
        // the whole object, not its first part.
        let writeBackPublished = false;
        if (config.writeBack && !partialObject) {
            writeBackPublished = await publishExtractedEvent(
                ctx,
                config,
                identity,
                sourceUri,
                technical,
                ctx.correlation_id,
            );
        }

        // 5. Optionally promote the source_original representation: add the
        //    "original" purpose and write the probed technical metadata onto it.
        //    Conditional on: config.promoteSourceOriginal and the accessor having
        //    been constructible (ASSET_SERVICE_URL + tenant id) — reusing the one
        //    built for source resolution rather than making a second.
        let sourceRepPromoted = false;
        if (config.promoteSourceOriginal && accessor && identity.assetId && !partialObject) {
            sourceRepPromoted = await promoteWithAccessor(
                accessor,
                identity.assetId,
                technical,
                ctx.logger,
            );
        }

        const outputData = {
            ...technical,
            // Also nested under `technical` so downstream update-asset-metadata
            // nodes can sourcePath="technical" (the representation-metadata
            // embedded write). Top-level fields stay for references like
            // {{nodes.source_media_info.output.video.format}}.
            technical,
            asset_id: identity.assetId,
            tenant_id: identity.tenantId,
            metadata_namespace: config.metadataNamespace,
            write_back_published: writeBackPublished,
            source_rep_promoted: sourceRepPromoted,
        };

        // The middleware persists output.json (as the node-IO envelope),
        // metadata.json, resolved-config.json and — on failure — error.json,
        // then reports them all on NodeRunCompleted. The probe's own read
        // statistics ride on the output payload, where they belong.
        return {
            ...outputData,
            partial_object: partialObject,
            probe: {
                bytes_read: technical.bytes_read,
                file_size_bytes: technical.file_size_bytes,
                partial_read: technical.partial_read,
                components: probes.length,
                partial_object: partialObject,
            },
        };
    }
});
