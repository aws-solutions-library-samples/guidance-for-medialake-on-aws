/**
 * Locations named by storage root and key, for nodes that register what they wrote.
 *
 * The asset service takes a Location as `{rootId, key, versionId?, storageClass?}` and
 * derives the bucket and URI from the tenant's storage root; it never accepts a bucket
 * or a URI from a caller. A node writes to one of the platform's buckets, each a
 * reserved root: `managed:derived` (Derived, CloudFront-served), `managed:pipeline-data`
 * (the pipeline working bucket) and `managed:media-assets` (the upload bucket).
 *
 * Mirrors `medialake_node_core.locations` in the Python middleware.
 */

export const MANAGED_DERIVED = "managed:derived";
export const MANAGED_PIPELINE_DATA = "managed:pipeline-data";
export const MANAGED_MEDIA_ASSETS = "managed:media-assets";

export interface RootLocation {
    rootId: string;
    key: string;
    versionId?: string;
    storageClass?: string;
}

export class UnknownStorageBucketError extends Error {
    constructor(bucket: string, known: string[]) {
        super(`bucket ${JSON.stringify(bucket)} is not a managed storage root (known: ${known.join(", ")})`);
        this.name = "UnknownStorageBucketError";
    }
}

/** `s3://bucket/key` -> `[bucket, key]`, the key kept byte for byte. */
export function splitS3Uri(uri: string): [string, string] {
    if (typeof uri !== "string" || !uri.startsWith("s3://")) {
        throw new Error(`not an s3:// URI: ${JSON.stringify(uri)}`);
    }
    const rest = uri.slice("s3://".length);
    const slash = rest.indexOf("/");
    const bucket = slash < 0 ? rest : rest.slice(0, slash);
    const key = slash < 0 ? "" : rest.slice(slash + 1);
    if (!bucket || !key) throw new Error(`an s3:// URI needs a bucket and a key: ${JSON.stringify(uri)}`);
    return [bucket, key];
}

export class StorageRoots {
    readonly buckets: Readonly<Record<string, string>>;

    constructor(buckets: Record<string, string>) {
        this.buckets = Object.fromEntries(Object.entries(buckets).filter(([, b]) => Boolean(b)));
    }

    static fromEnvironment(opts: { derivedBucket?: string; dataBucket?: string; mediaAssetsBucket?: string } = {}): StorageRoots {
        return new StorageRoots({
            [MANAGED_DERIVED]: opts.derivedBucket || process.env.DERIVED_BUCKET || "",
            [MANAGED_PIPELINE_DATA]:
                opts.dataBucket || process.env.PIPELINE_DATA_BUCKET || process.env.DATA_BUCKET || "",
            [MANAGED_MEDIA_ASSETS]: opts.mediaAssetsBucket || process.env.MEDIA_ASSETS_BUCKET || "",
        });
    }

    rootForBucket(bucket: string): string {
        for (const [rootId, name] of Object.entries(this.buckets)) {
            if (name === bucket) return rootId;
        }
        throw new UnknownStorageBucketError(bucket, Object.values(this.buckets).sort());
    }

    /** The Location to register for an object written at `s3://bucket/key` (a prefix is a valid key). */
    location(uri: string, opts: { versionId?: string; storageClass?: string } = {}): RootLocation {
        const [bucket, key] = splitS3Uri(uri);
        const out: RootLocation = { rootId: this.rootForBucket(bucket), key };
        if (opts.versionId) out.versionId = opts.versionId;
        if (opts.storageClass) out.storageClass = opts.storageClass;
        return out;
    }
}
