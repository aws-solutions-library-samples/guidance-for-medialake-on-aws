/**
 * Where each provider is allowed to serve its generated artifacts from.
 *
 * A provider's result payload names the URL of the image/audio/video it produced,
 * and the worker downloads it. That URL is provider-controlled data, so it is
 * fetched through `safe-fetch.ts` with this allowlist on top of the private-address
 * rules: a compromised or confused response cannot point the worker at an
 * arbitrary public host either.
 *
 * | provider     | hosts                                                       |
 * |--------------|-------------------------------------------------------------|
 * | `fal`        | `*.fal.media` (incl. `fal.media`, `v3.fal.media`), `*.fal.run`, `*.fal.ai`, `storage.googleapis.com` (fal's `falserverless` bucket, used by older endpoints) |
 * | `higgsfield` | `*.higgsfield.ai`, `*.cloudfront.net` (Higgsfield's media CDN)  |
 *
 * When an operator points fal at a custom endpoint (`credentials.endpoint`, a proxy),
 * that endpoint's own hostname is admitted too, for that result only
 * (`MediaGenerationResult.extraArtifactHosts`).
 *
 * Providers that return artifact bytes inline (Bedrock, Meta Muse Image) hand them
 * over as `data:` URIs, which are decoded and never fetched; a hosted URL from such
 * a provider is refused, because no host has been established for it. Adding a
 * provider that serves hosted artifacts means adding its hosts here.
 *
 */

import type { HostRule } from './safe-fetch.js';

export const PROVIDER_ARTIFACT_HOSTS: Readonly<Record<string, readonly HostRule[]>> = {
    fal: ['.fal.media', '.fal.run', '.fal.ai', 'storage.googleapis.com'],
    higgsfield: ['.higgsfield.ai', '.cloudfront.net'],
    // Hugging Face router outputs, keyed by downstream.
    // Hosts observed in a recorded probe. A shared suffix (`.cloudfront.net`,
    // `storage.googleapis.com`) is never admitted for these: WaveSpeed's exact
    // distribution is named instead. `.fal.media` and `replicate.delivery` are the
    // providers' own domains. A downstream not listed here has no artifact host, so a
    // URL output from it is refused until one is observed and reviewed.
    'huggingface:fal-ai': ['.fal.media'],
    'huggingface:replicate': ['replicate.delivery', '.replicate.delivery'],
    'huggingface:wavespeed': ['d2h7xmz5gqybh9.cloudfront.net'],
};

/** The artifact host allowlist for `provider`; empty (admits nothing) when unknown. */
export function artifactHostsFor(provider: string): readonly HostRule[] {
    return PROVIDER_ARTIFACT_HOSTS[provider] ?? [];
}

/**
 * Largest provider artifact buffered in memory. Generated clips are tens of MB in
 * practice; this bounds a hostile or broken response, not a legitimate one.
 */
export const PROVIDER_ARTIFACT_MAX_BYTES = 512 * 1024 * 1024;

/** Whole-download deadline for one provider artifact. */
export const PROVIDER_ARTIFACT_TIMEOUT_MS = 5 * 60 * 1000;
