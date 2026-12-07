/**
 * Image DZI Tiles node handler (1.0.0) — TypeScript + Sharp (libvips dzsave).
 *
 *
 * Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master:
 * `sharp(...).webp().tile({ size, overlap, layout: "dz" })` writes `image.dzi`
 * + `image_files/{level}/{col}_{row}.webp` into Lambda /tmp, and the handler
 * uploads the tree under this node's own `artifacts/tiles/` prefix.
 *
 * Gating: sources below `threshold_mp` megapixels (default 12) skip tiling
 * entirely — the output data carries `{ skipped: true }` and no `tiles`
 * result. The viewing proxy is sufficient at those sizes.
 *
 * Wrapped in the JS `nodeHandler` middleware (the peer of the Python
 * `@node_handler` decorator), which owns input resolution, document
 * persistence, lineage events, metering and the SFN response.
 *
 * Tiles are uploaded here rather than handed to the middleware as byte
 * artifacts, for one reason: a pyramid is thousands of small objects, and one
 * artifact RECORD per tile would bury the step row (and the step inspector)
 * under thousands of entries. Only `image.dzi` — the descriptor a viewer
 * actually opens — is recorded, by reference.
 *
 * Publishing follows the platform's stage-then-copy rule for managed essence:
 * every object is staged under this node's own `artifacts/tiles/` prefix
 * (execution-scoped, so step evidence can see the run's output), then
 * server-side-copied to a tenant-scoped Derived location under ONE
 * representation id. `output.tiles` carries a ready-to-register managed
 * component set for a downstream `representation-register` (derive) node —
 * the frontend's `extractDziPath` finds the managed `.dzi` location on the
 * registered `tiles`-purpose representation, and the descriptor's relative
 * `image_files/...` links resolve because the pyramid's layout is preserved
 * under the representation prefix.
 */

import { promises as fs } from "fs";
import { tmpdir } from "os";
import { join, relative, sep } from "path";
import sharp from "sharp";
// Path B: bundled via relative import (esbuild includes it; the layer is not
// attached to node Lambdas).
import {
    guessContentType,
    nodeHandler,
    NodeContractError,
    StorageRoots,
    NodeOutput,
    type NodeContext,
    type NodeInput,
} from "../../../../../layers/node-middleware-js/nodejs/node_middleware/index";

/** Concurrent tile uploads (pyramids are thousands of small objects). */
const UPLOAD_CONCURRENCY = 16;

/** Artifact sub-prefix the pyramid is written under. */
export const TILES_PREFIX = "tiles/";
export const DZI_ARTIFACT = `${TILES_PREFIX}image.dzi`;

/** True when the source is large enough to be worth tiling. */
export const shouldTile = (width: number, height: number, thresholdMp: number): boolean =>
    (width * height) / 1_000_000 >= thresholdMp;

/** Recursively collect every file path under `dir`. */
const walkFiles = async (dir: string): Promise<string[]> => {
    const entries = await fs.readdir(dir, { withFileTypes: true });
    const files: string[] = [];
    for (const entry of entries) {
        const full = join(dir, entry.name);
        if (entry.isDirectory()) files.push(...(await walkFiles(full)));
        else files.push(full);
    }
    return files;
};

/**
 * Upload every file under `rootDir` to this node's `artifacts/{namePrefix}`.
 *
 * Writes go through `ctx.s3`, so every object is execution-prefix enforced
 * (P-S3-2) and carries the correlation-id metadata stamp.
 */
const uploadTree = async (
    ctx: NodeContext,
    rootDir: string,
    namePrefix: string,
): Promise<string[]> => {
    const files = await walkFiles(rootDir);
    const names: string[] = [];
    let index = 0;
    const workers = Array.from(
        { length: Math.min(UPLOAD_CONCURRENCY, files.length) },
        async () => {
            while (index < files.length) {
                const file = files[index++];
                const rel = relative(rootDir, file).split(sep).join("/");
                const name = `${namePrefix}${rel}`;
                names.push(name);
                await ctx.s3.putBytes(
                    ctx.s3.nodeArtifactUri(ctx.instance_id, name),
                    await fs.readFile(file),
                    guessContentType(name),
                );
            }
        },
    );
    await Promise.all(workers);
    return names.sort();
};

/**
 * Server-side copy every staged pyramid object to its managed Derived key.
 *
 * The relative layout under the representation prefix mirrors the staged
 * layout exactly (`image.dzi` + `image_files/...`), so the descriptor's
 * relative tile links keep working when the viewer opens the managed copy.
 * Copies are `copyToManaged` — the staged source is prefix-enforced, and no
 * tile bytes flow back through the Lambda.
 */
const publishTree = async (
    ctx: NodeContext,
    stagedNames: string[],
    managedPrefixUri: string,
): Promise<void> => {
    let index = 0;
    const workers = Array.from(
        { length: Math.min(UPLOAD_CONCURRENCY, stagedNames.length) },
        async () => {
            while (index < stagedNames.length) {
                const name = stagedNames[index++];
                const rel = name.slice(TILES_PREFIX.length);
                await ctx.s3.copyToManaged({
                    stagedUri: ctx.s3.nodeArtifactUri(ctx.instance_id, name),
                    destinationUri: `${managedPrefixUri}${rel}`,
                    contentType: guessContentType(name),
                });
            }
        },
    );
    await Promise.all(workers);
};

/** Resolve `(asset_id, tenant_id)` from the upstream payload / context. */
export const resolveAssetIdentity = (
    ctx: NodeContext,
    inputs: NodeInput,
): { assetId: string; tenantId: string } => {
    const data = inputs.data as Record<string, unknown>;
    const detail = (data.detail ?? {}) as Record<string, unknown>;
    const assetId = String(
        (typeof ctx.config.asset_id === "string" && ctx.config.asset_id) ||
            detail.asset_id ||
            detail.assetId ||
            data.asset_id ||
            data.assetId ||
            "",
    );
    if (!assetId || assetId.includes("{{")) {
        throw new NodeContractError(
            "Missing or unresolved asset_id; provide config.asset_id or an " +
                "ingest payload carrying detail.asset_id.",
        );
    }
    const tenantId = String(detail.tenant_id ?? data.tenant_id ?? ctx.tenant_id ?? "");
    return { assetId, tenantId };
};

/** Resolve the source image URI from the node's input, then its config. */
export const resolveSourceUri = (ctx: NodeContext, inputs: NodeInput): string => {
    const fromInput = inputs.data.source_uri;
    const fromConfig = ctx.config.source_uri;
    const sourceUri = (typeof fromInput === "string" && fromInput) || fromConfig;
    if (typeof sourceUri !== "string" || !sourceUri) {
        // A missing source is a config/wiring error: re-running cannot fix it.
        throw new NodeContractError("source_uri missing from input.data and config");
    }
    return sourceUri;
};

export const handler = nodeHandler(async (ctx, inputs) => {
    const sourceUri = resolveSourceUri(ctx, inputs);
    const thresholdMp = Number(ctx.config.threshold_mp ?? 12);
    const tileSize = Number(ctx.config.tile_size ?? 256);
    const tileOverlap = Number(ctx.config.tile_overlap ?? 1);
    const quality = Number(ctx.config.output_quality ?? 80);

    // Scratch space for the local pyramid; cleaned up in every exit path.
    const workDir = join(tmpdir(), `dzi-${ctx.instance_id}-${Date.now()}`);

    try {
        // 1. Fetch source bytes + probe dimensions for the threshold gate.
        const buffer = Buffer.from(await ctx.s3.getBytes(sourceUri));
        const metadata = await sharp(buffer, { limitInputPixels: false }).metadata();
        const width = metadata.width ?? 0;
        const height = metadata.height ?? 0;

        // 2. Threshold gate — below it, tiling is skipped by design.
        if (!shouldTile(width, height, thresholdMp)) {
            const megapixels = ((width * height) / 1_000_000).toFixed(1);
            return {
                skipped: true,
                reason: `below tiling threshold (${megapixels}MP < ${thresholdMp}MP)`,
                width,
                height,
            };
        }

        // 3. Build the pyramid locally: image.dzi + image_files/.
        await fs.mkdir(workDir, { recursive: true });
        await sharp(buffer, { limitInputPixels: false })
            .webp({ quality })
            .tile({ size: tileSize, overlap: tileOverlap, layout: "dz" })
            .toFile(join(workDir, "image.dz"));

        // 4. Stage the tree under artifacts/tiles/ (dzi + all tiles) —
        //    execution-scoped, visible to step evidence.
        const stagedNames = await uploadTree(ctx, workDir, TILES_PREFIX);
        const dziUri = ctx.s3.nodeArtifactUri(ctx.instance_id, DZI_ARTIFACT);

        // 5. Publish: server-side copy every staged object to a tenant-scoped
        //    Derived prefix under ONE representation id, preserving layout.
        const { assetId, tenantId } = resolveAssetIdentity(ctx, inputs);
        const derivedBucket = ctx.derived_bucket;
        if (!derivedBucket) {
            throw new NodeContractError(
                "DERIVED_BUCKET not configured (ctx.derived_bucket empty)",
            );
        }
        const repId = `rep-${Math.random().toString(16).slice(2, 10).padEnd(8, "0")}`;
        const managedPrefixUri =
            `s3://${derivedBucket}/tenant/${tenantId}/assets/${assetId}` +
            `/representations/${repId}/v1/`;
        await publishTree(ctx, stagedNames, managedPrefixUri);
        // Registered by storage root and key (1.0.2): the Derived bucket is managed:derived.
        const roots = StorageRoots.fromEnvironment({ derivedBucket });
        const managedDziUri = `${managedPrefixUri}image.dzi`;

        return new NodeOutput({
            data: {
                skipped: false,
                tiles: {
                    // Managed (canonical) locations — what registration records
                    // and the viewer opens via /media/tiles/.
                    dzi_s3_uri: managedDziUri,
                    tiles_prefix: managedPrefixUri,
                    // Staged (execution-scoped) copies — step-evidence view.
                    staged_dzi_s3_uri: dziUri,
                    staged_tiles_prefix: ctx.s3.nodeArtifactUri(ctx.instance_id, TILES_PREFIX),
                    file_count: stagedNames.length,
                    tile_size: tileSize,
                    overlap: tileOverlap,
                    width,
                    height,
                    // Ready-to-register component set for a downstream
                    // representation-register (derive) node: the descriptor
                    // location is what the frontend's extractDziPath keys on
                    // (managed uri ending .dzi); the pyramid rides as a
                    // prefix component beside it.
                    technical: {
                        mediaType: "image",
                        format: "dzi",
                        width,
                        height,
                        tile_size: tileSize,
                        overlap: tileOverlap,
                        file_count: stagedNames.length,
                    },
                    components: [
                        {
                            kind: "image",
                            format: "dzi",
                            locations: [roots.location(managedDziUri)],
                        },
                        {
                            kind: "tile_pyramid",
                            format: "webp",
                            locations: [roots.location(managedPrefixUri)],
                        },
                    ],
                },
            },
            // By-reference: the bytes are already staged above. Only the
            // descriptor is recorded — see the module docstring.
            artifacts: { [DZI_ARTIFACT]: dziUri },
        });
    } finally {
        // Lambda sandboxes are reused — never leak pyramid files in /tmp.
        await fs.rm(workDir, { recursive: true, force: true }).catch(() => {});
    }
});
