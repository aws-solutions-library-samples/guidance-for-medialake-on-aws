/**
 * Image Metadata Extract node handler (1.0.0) — TypeScript + Sharp.
 *
 * Wrapped in the JS `nodeHandler` middleware, which is the peer of the Python
 * `@node_handler` decorator: it resolves this node's input from S3, persists
 * `output.json` / `metadata.json` / `resolved-config.json` (and `error.json`
 * on failure) under the execution prefix, publishes the `NodeRun*` lineage
 * events that carry the step's evidence, meters the invocation, and returns the
 * slim `{payload_uri, status, correlation_id}` response. This file therefore
 * contains only what is specific to extracting image metadata.
 *
 * EXIF / IPTC / XMP payloads are returned by Sharp as opaque Buffers — we
 * surface only their presence as booleans to keep the output JSON-safe and
 * small. Callers who need the raw tables should decode them directly.
 */

import sharp, { type ChannelStats } from "sharp";
// Path B: bundled via relative import (esbuild includes it; the layer is not
// attached to node Lambdas).
import {
    nodeHandler,
    NodeContractError,
    type NodeContext,
    type NodeInput,
} from "../../../../../layers/node-middleware-js/nodejs/node_middleware/index";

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
    const buffer = Buffer.from(await ctx.s3.getBytes(sourceUri));

    const image = sharp(buffer);
    const metadata = await image.metadata();
    const stats = await image.stats();

    return {
        width: metadata.width,
        height: metadata.height,
        format: metadata.format,
        size_bytes: buffer.length,
        channels: metadata.channels,
        space: metadata.space,
        depth: metadata.depth,
        density: metadata.density,
        has_alpha: metadata.hasAlpha ?? false,
        exif_present: Boolean(metadata.exif),
        iptc_present: Boolean(metadata.iptc),
        xmp_present: Boolean(metadata.xmp),
        stats: {
            channels: stats.channels.map((channel: ChannelStats) => ({
                min: channel.min,
                max: channel.max,
                mean: channel.mean,
                stdev: channel.stdev,
            })),
            is_opaque: stats.isOpaque,
            entropy: stats.entropy,
        },
    };
});
