/**
 * Internal audio-model discovery — the audio-intelligence catalog entries (A5).
 *
 * These are models this deployment publishes to itself, so there is no `/models`
 * endpoint to fetch. Every one comes from the runtime table:
 * each installed Model's `descriptor.catalog` (display name, capability, speech, limits)
 * and its routed home Deployment's target descriptor, which picks the transport
 * (`sagemaker-async` → `internal-sagemaker`, `lambda-container` → `internal-lambda`) and
 * carries the billing facts ({@link audioEntriesFromRuntime}). There is no environment
 * catalog any more.
 *
 * Why a separate module rather than a branch inside the ONNX sync: the two
 * registries answer different questions. An ONNX entry declares an EMBEDDING
 * contract (`vectorDim`, `inputMedia`, `maxBatch`) which is what makes a vector
 * index creatable; an audio entry declares a capability, a transport and a duration
 * cap. Folding them together would mean one parser validating two disjoint shapes
 * and admitting entries missing whichever half it happened not to check.
 *
 */

import { billingFromTarget, type InternalBilling } from '../../infra/compute-pricing.js';
import type { HomeCatalogRow, RuntimeDescriptorClient } from '../../infra/runtime-descriptors.js';
import { runtimeDescriptors } from '../../infra/runtime-descriptors.js';
import { SingleHomeRouteChooser } from '../../application/route-chooser.js';
import { Logger } from '@aws-lambda-powertools/logger';
import type {
    Capability,
    ModelTransport,
    ProviderModel,
    SpeechCapabilitiesSpec,
} from '../../domain/models.js';

const logger = new Logger({ serviceName: 'catalog-sync-internal-audio' });

/** One model's audio catalog entry, built from its runtime descriptors. */
export interface AudioCatalogEntry {
    modelId: string;
    displayName?: string;
    version: string;
    capability: Capability;
    transport: ModelTransport;
    maxDurationSeconds: number;
    /**
     * Speech-capability descriptor, present only on a transcription/diarization model
     * (the package's `spec.speech`, parsed by `runtime-descriptors.ts`).
     */
    speech?: SpeechCapabilitiesSpec;
    /**
     * What this model's AWS bill is measured in (the routed Deployment's target
     * descriptor). Picks the Price List rate catalog sync prices it at; carries no rate.
     */
    billing?: InternalBilling;
}

/**
 * The Strands Decider's engine limits, fixed by the upstream engine and the export
 * (the upstream engine's vision docs: at most 4 images; `strands_decider_config.json`:
 * max_length 4096). Not in the registry because they are properties of the engine
 * contract the serving image implements, not of a deployment's configuration.
 */
const DECIDER_MAX_IMAGES = 4;
const DECIDER_MAX_LENGTH = 4096;

/** The capabilities an audio entry may declare — mirrors `AUDIO_CAPABILITIES`. */
const ALLOWED_CAPABILITIES = new Set<string>(['audio', 'transcribe', 'decide']);

/**
 * Return the internal audio catalog for a tenant from the runtime entries
 * ({@link loadRuntimeAudioEntries}).
 *
 * `inputModalities` is `['audio']`; the output modality follows the capability —
 * a `transcribe` model answers with text, while separation and structure answer
 * with S3 artifacts, which is `metadata` rather than any media modality (the bytes
 * they produce are referenced, never returned).
 *
 * `responseStreamingSupported` is false and the inference type is `ON_DEMAND`:
 * these endpoints answer asynchronously through the job path, and neither field has
 * a value that would express that — `supportsAsyncJobs` is derived from the
 * capability elsewhere, and the async-only refusal lives in the invoke path where a
 * caller can be told what to do instead.
 *
 * The duration cap rides `audioAnalysis` — a declared capability spec, mirroring
 * `mediaEmbedding` — rather than `metadata`, whose shape is a closed set of
 * token/pricing facts that mean nothing for an audio model.
 */
export function syncInternalAudioModels(
    tenantId: string,
    entries: readonly AudioCatalogEntry[],
): ProviderModel[] {
    if (entries.length === 0) {
        logger.info('No internal audio models published for this deployment', {
            reason: 'no installed runtime audio, transcription or decision model',
        });
        return [];
    }
    const now = new Date().toISOString();
    logger.info('Seeding internal audio-intelligence catalog', {
        count: entries.length,
        modelIds: entries.map((e) => e.modelId),
    });
    return entries.map((entry) => (entry.capability === 'decide' ? deciderRow(tenantId, entry, now) : {
        providerId: 'internal',
        tenantId,
        providerModelId: entry.modelId,
        modelName: entry.displayName ?? entry.modelId,
        providerName: 'Media Lake (Self-hosted)',
        // Same reasoning as the ONNX entries: the endpoint runs in the deployment's
        // own region and the row is read in the same account, so there is no
        // cross-region case to express. Empty rather than guessed.
        region: '',
        inputModalities: ['audio'],
        outputModalities: entry.capability === 'transcribe' ? ['text'] : ['metadata'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: entry.transport,
        audioAnalysis: {
            modelVersion: entry.version,
            maxDurationSeconds: entry.maxDurationSeconds,
        },
        // Present only on a transcription/diarization model (MOSS). Carried onto the
        // ProviderModel so the resolver can carry it onto the ResolvedModel and the
        // invoke path can refuse an unsupported capability with a typed 422.
        ...(entry.speech ? { speech: entry.speech } : {}),
    }));
}

/**
 * A `decide` entry is installed and served like the Lambda audio models but is not an
 * audio model: it
 * reads text and images and answers with probabilities. So its row declares
 * `inputModalities: ['text', 'image']`, `outputModalities: ['metadata']` and a
 * `decision` spec — whose presence IS the capability (`deriveCapabilities`) — and no
 * `audioAnalysis`, which would otherwise mis-declare it as something that reads sound.
 */
function deciderRow(tenantId: string, entry: AudioCatalogEntry, now: string): ProviderModel {
    return {
        providerId: 'internal',
        tenantId,
        providerModelId: entry.modelId,
        modelName: entry.displayName ?? entry.modelId,
        providerName: 'Media Lake (Self-hosted)',
        region: '',
        inputModalities: ['text', 'image'],
        outputModalities: ['metadata'],
        responseStreamingSupported: false,
        inferenceTypesSupported: ['ON_DEMAND'],
        status: 'active',
        lastSyncedAt: now,
        transport: entry.transport,
        decision: {
            modelVersion: entry.version,
            maxImages: DECIDER_MAX_IMAGES,
            maxLength: DECIDER_MAX_LENGTH,
        },
    };
}


// ─── Runtime descriptors ─────────────────────────────────

/** The transport each runtime driver is invoked through. */
const TRANSPORT_BY_DRIVER: Readonly<Record<string, ModelTransport>> = {
    'sagemaker-async': 'internal-sagemaker',
    'lambda-container': 'internal-lambda',
};
const chooser = new SingleHomeRouteChooser();

/**
 * One model's audio catalog entry from its runtime descriptors, or null when the row is
 * not an audio, transcription or decision model on a runtime driver (or cannot be one yet).
 *
 * `modelId` ← `providerModelId`; `displayName` ← `catalog.displayName`; `version` ← the
 * Model's serving version; `capability` ← `descriptor.capability`; `transport` ← the home
 * Deployment's driver (`internal-sagemaker` or `internal-lambda`); `maxDurationSeconds` ←
 * `catalog.limits.maxInputDurationSeconds`; `speech` ← `catalog.speech`; `billing` ← the
 * routable home Deployment's `billing`, absent until it is `ready`.
 */
export function audioEntryFromRuntime(row: HomeCatalogRow): AudioCatalogEntry | null {
    const descriptor = row.model.descriptor;
    const [home] = row.homeDeployments.filter((d) => d.driverId in TRANSPORT_BY_DRIVER);
    if (!home) return null;
    if (!descriptor) {
        logger.warn('Runtime model has no descriptor; not published', {
            installationId: row.installationId,
            providerModelId: row.providerModelId,
        });
        return null;
    }
    if (!ALLOWED_CAPABILITIES.has(descriptor.capability)) return null;
    const maxDurationSeconds = descriptor.catalog.limits.maxInputDurationSeconds;
    if (maxDurationSeconds === null) {
        logger.warn('Runtime audio model declares no maxInputDurationSeconds; not published', {
            providerModelId: row.providerModelId,
        });
        return null;
    }
    // The Deployment a job would be pinned to now; its billing prices the model.
    const [routable] = chooser.candidates({
        view: { model: row.model, deployments: row.homeDeployments },
        idempotencyKey: 'catalog-sync',
        attempt: 0,
    });
    const billing = routable?.targetDescriptor ? billingFromTarget(routable.targetDescriptor) : undefined;
    const speech = descriptor.catalog.speech;
    return {
        modelId: row.providerModelId,
        ...(descriptor.catalog.displayName ? { displayName: descriptor.catalog.displayName } : {}),
        version: row.model.desiredVersion,
        capability: descriptor.capability as Capability,
        transport: TRANSPORT_BY_DRIVER[home.driverId],
        maxDurationSeconds,
        ...(speech
            ? {
                  speech: {
                      segmentTimestamps: speech.segmentTimestamps,
                      wordTimestamps: speech.wordTimestamps,
                      diarization: speech.diarization,
                      maxSpeakers: speech.maxSpeakers,
                      languages: [...speech.languages],
                      maxSinglePassSeconds: speech.maxSinglePassSeconds,
                  },
              }
            : {}),
        ...(billing ? { billing } : {}),
    };
}

export function audioEntriesFromRuntime(rows: readonly HomeCatalogRow[]): AudioCatalogEntry[] {
    return rows.map(audioEntryFromRuntime).filter((e): e is AudioCatalogEntry => e !== null);
}

/**
 * The runtime audio entries for this deployment (`location-index` Query, never a Scan).
 * Empty, with a log line, when no runtime table is wired; a read failure THROWS, so
 * catalog sync never mistakes an outage for every model withdrawn.
 */
export async function loadRuntimeAudioEntries(
    client: RuntimeDescriptorClient | null = runtimeDescriptors(),
): Promise<AudioCatalogEntry[]> {
    if (!client) {
        logger.info('No runtime table wired; no internal audio models published');
        return [];
    }
    return audioEntriesFromRuntime(await client.listHomeCatalog());
}
