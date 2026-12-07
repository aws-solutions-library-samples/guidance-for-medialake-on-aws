/**
 * The shipped Hugging Face catalog as the Models Service reads it.
 *
 * The source is `extensions/models/huggingface-catalog.yaml`; the JSON imported here is
 * generated from it by `scripts/model_runtime/render_hf_catalog.py`, and extension lint
 * gate G22 fails when the two disagree. esbuild bundles the JSON into each function.
 */

import generated from './huggingface-catalog.generated.json' with { type: 'json' };

export type TrainsOnInput = 'true' | 'false' | 'unknown';
export type TaskGroup = 'images' | 'video' | 'speech';
export type RemoteTask =
    | 'text-to-image'
    | 'image-to-image'
    | 'text-to-video'
    | 'image-to-video'
    | 'automatic-speech-recognition'
    | 'text-to-speech';

export interface DownstreamPosture {
    company: string;
    trainsOnInput: TrainsOnInput;
    retention: string;
    sources: string[];
    reviewedAt: string;
}

export interface RemoteCatalogModel {
    repo: string;
    task: RemoteTask;
    license: string;
    trust: 'tested' | 'reviewed';
    reviewedAt: string;
}

export interface HuggingFaceCatalog {
    recommendedDownstream: { version: number } & Record<TaskGroup, string[]>;
    taskGroups: Record<TaskGroup, RemoteTask[]>;
    downstreams: Record<string, DownstreamPosture>;
    remote: RemoteCatalogModel[];
}

export const HUGGINGFACE_CATALOG: Readonly<HuggingFaceCatalog> = Object.freeze(
    generated as unknown as HuggingFaceCatalog,
);

/** The downstreams "Use recommended" writes, de-duplicated, in catalog order. */
export function recommendedDownstreams(catalog: HuggingFaceCatalog = HUGGINGFACE_CATALOG): string[] {
    const { images, video, speech } = catalog.recommendedDownstream;
    return [...new Set([...images, ...video, ...speech])];
}

/**
 * A downstream's posture for R13, with "not listed" folded into `unknown`.
 *
 * Unknown is treated as `trainsOnInput: true`: such a downstream needs a recorded
 * operator acceptance before it can be allowed or called.
 */
export function postureOf(
    downstream: string,
    catalog: HuggingFaceCatalog = HUGGINGFACE_CATALOG,
): DownstreamPosture | null {
    return catalog.downstreams[downstream] ?? null;
}

/** Whether a downstream may be used without a recorded acceptance. */
export function postureAllowsByDefault(
    downstream: string,
    catalog: HuggingFaceCatalog = HUGGINGFACE_CATALOG,
): boolean {
    return postureOf(downstream, catalog)?.trainsOnInput === 'false';
}
