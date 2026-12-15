/**
 * Audio-analysis processors — source separation and music-structure analysis.
 *
 * Audio-intelligence A5. Both
 * capabilities are served by in-account SageMaker **asynchronous** endpoints, so
 * neither can finish inside one worker invocation: separation on a full-length
 * asset is minutes of GPU wall clock plus a scale-to-zero cold start. They
 * therefore use the same third outcome the embedding processor introduced —
 * `pending` + `requeueJob` — which is the established way this service holds a
 * long provider run without occupying a Lambda for it.
 *
 * The shape of one pickup:
 *
 * 1. **First pickup** (no persisted handle): resolve the model, build the
 *    contract request from the stored `/invoke` request, submit
 *    `InvokeEndpointAsync`, persist the inference id and the OUTPUT LOCATION
 *    SageMaker assigned, return `pending`.
 * 2. **Later pickups**: poll the locations SageMaker assigned, read back off the
 *    persisted handle. Still running → `pending` again; done → `done` with the S3
 *    result URI; failed → throw so the runner records the failure and publishes
 *    the terminal events.
 *
 * Why the assigned location is persisted rather than re-derived: SageMaker does not
 * name the response object after the `InferenceId` the caller supplies — it assigns
 * its own id. A request staged as `async-input/dda89597-….json` had its response
 * written to `async-output/93c9c009-….out`. A re-derived path is therefore a key that
 * never appears, and because a missing key is the legitimate "still running" answer,
 * the job does not fail on it: it polls to the deadline with the work long finished.
 *
 * **Which endpoint.** Never the environment and never the request: the model's runtime
 * descriptor (`infra/runtime-descriptors.ts`) names its Deployments, the route chooser
 * picks one (currently the single home Deployment), and the job is PINNED to it on the job
 * item before the submit (`application/pinned-route.ts`). The handle
 * names the pinned Deployment too, and every later pickup polls through that Deployment's
 * target descriptor — never another one, even if the chooser would now pick differently.
 * Only a submit SageMaker provably did not accept (`not_accepted`) is decided again.
 *
 * The submit / poll / park / bound lifecycle is the shared provider-task runner
 * (`provider-task.ts`); this module supplies the SageMaker adapter. Policy: start and
 * park (no inline wait; separation is minutes of GPU time), re-drive every 60 s, at
 * most 120 pickups. A throttled submit or read parks instead of failing.
 *
 * **The result is not returned inline.** `result` carries the S3 URI of the
 * container's `result.json` and a small summary. A stem manifest references
 * four WAV/FLAC files per music region and a structure result carries beat arrays;
 * putting either in a job record would breach DynamoDB's item limit on exactly the
 * long assets that matter most.
 *
 * **AudioShake** (`provider: 'audioshake'`) serves separation through the same entry
 * point and the same outcome shape, but none of the SageMaker transport: it is
 * delegated whole to `audioshake-task.ts`, and any other mode is refused.
 */

import type { RoutePolicyContext } from '../../application/route-chooser.js';
import { routeContextFor } from '../../infra/route-context.js';
import { Logger } from '@aws-lambda-powertools/logger';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import { resolveServingInstance, type PricedInstance } from '../../infra/serving-instance.js';
import type { UsageQuantities, UsageUnit } from '../../domain/models.js';
import {
    AUDIO_MAX_POLL_ATTEMPTS,
    AUDIO_REQUEUE_DELAY_SECONDS,
} from '../../domain/job-deadlines.js';
import { AudioShakeApiError } from '../../infra/audioshake-client.js';
import {
    runProviderTask,
    type ProviderTaskAdapter,
    type TaskStepContext,
} from './provider-task.js';
import { isThrottlingError } from '../../infra/aws-errors.js';
import {
    SageMakerInvocationError,
    SageMakerNotConfiguredError,
    SageMakerRequestError,
    endpointFromTarget,
    pollAsyncInference,
    sagemakerAcceptanceOf,
    submitAsyncInference,
    type SageMakerEndpointEntry,
    failureLocationFor,
} from '../../infra/drivers/sagemaker-async.js';
import {
    RUNTIME_TABLE_ENV,
    runtimeDescriptors,
    type RuntimeDescriptorClient,
    type RuntimeModelView,
    type TargetDescriptor,
} from '../../infra/runtime-descriptors.js';
import {
    getJobRouting,
    pinJobRoute,
    recordRouteAcceptance,
} from '../../infra/invocation-repository.js';
import { SingleHomeRouteChooser, type RouteChooser } from '../../application/route-chooser.js';
import { submitPinned, type RoutePinStore } from '../../application/pinned-route.js';
import type { HandleRouting } from '../../domain/job-routing.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import { processAudioShakeSeparation } from './audioshake-task.js';

const logger = new Logger({ serviceName: 'models-audio-processor' });

/** What one pickup concluded. */
export type AudioOutcome =
    | {
          outcome: 'pending';
          providerInvocations: ProviderInvocationHandle[];
          requeueDelaySeconds: number;
      }
    | {
          outcome: 'done';
          result: Record<string, unknown>;
          usage: UsageQuantities;
          /** Units whose recorded quantity is an estimate, not the billable total. */
          incomplete?: UsageUnit[];
          /** Set when a pool of instance types served the job: the type to price at. */
          pricedInstance?: PricedInstance;
          providerInvocations: ProviderInvocationHandle[];
      };

/** Raised when the endpoint reported the run failed. */
export class AudioAnalysisFailedError extends Error {
    readonly code = 'AUDIO_ANALYSIS_FAILED';
    constructor(message: string) {
        super(message);
        this.name = 'AudioAnalysisFailedError';
    }
}

/** The `/invoke` request fields these modes read, as stored on the job record. */
interface StoredAudioRequest {
    mode?: string;
    input?: {
        audioUri?: string;
        /** `audio-transcribe` names the s3:// input `audioS3Uri`; separation uses `audioUri`. */
        audioS3Uri?: string;
        regions?: Array<{ startMs: number; endMs: number }>;
        stemsManifestUri?: string;
        language?: string;
        /** Additive `audio.model-request.v1` options (self-hosted speech models). */
        profile?: string;
        maxNewTokens?: number;
    };
    options?: Record<string, unknown>;
}

/** The stored `/invoke` request; these jobs are queued only by `/invoke` (`{ request, caller }`). */
function storedRequest(payload: HydratedJobPayload): StoredAudioRequest {
    return ((payload.requestPayload as { request?: unknown })?.request ?? {}) as StoredAudioRequest;
}

type Mode = 'audio-separate' | 'audio-structure' | 'audio-transcribe';
type Succeeded = { resultUri: string; summary?: Record<string, unknown> };

// ─── Routing dependencies (test seam) ───────────────────────────────────

/** What the SageMaker path reads the runtime table and writes the job pin through. */
export interface AudioRoutingDeps {
    descriptors: () => RuntimeDescriptorClient | null;
    chooser: RouteChooser;
    pinStore: (payload: Pick<HydratedJobPayload, 'tenantId' | 'jobId'>) => RoutePinStore;
    /** The tenant's location policy and the locations. */
    routeContext: (payload: Pick<HydratedJobPayload, 'tenantId'>) => Promise<RoutePolicyContext | undefined>;
}

function jobPinStore(payload: Pick<HydratedJobPayload, 'tenantId' | 'jobId'>): RoutePinStore {
    return {
        read: () => getJobRouting(payload.tenantId, payload.jobId),
        pin: (routing, expectedPrevious) =>
            pinJobRoute(payload.tenantId, payload.jobId, routing, expectedPrevious),
        recordAcceptance: (routingDecisionId, acceptance) =>
            recordRouteAcceptance(payload.tenantId, payload.jobId, routingDecisionId, acceptance),
    };
}

/**
 * The tenant's routing context, or none where no model catalog is wired (unit tests): the
 * policy lives in that table.
 */
function defaultRouteContext(tenantId: string): Promise<RoutePolicyContext | undefined> {
    if (!process.env.MODELS_CATALOG_TABLE_NAME) return Promise.resolve(undefined);
    return routeContextFor(tenantId, runtimeDescriptors());
}

const DEFAULT_DEPS: AudioRoutingDeps = {
    descriptors: runtimeDescriptors,
    chooser: new SingleHomeRouteChooser(),
    pinStore: jobPinStore,
    routeContext: (payload) => defaultRouteContext(payload.tenantId),
};
let deps: AudioRoutingDeps = DEFAULT_DEPS;

/** Test seam: the chooser hook, the descriptor client and the job-pin store. */
export function _setAudioRoutingDeps(overrides: Partial<AudioRoutingDeps>): void {
    deps = { ...DEFAULT_DEPS, ...overrides };
}

export function _resetAudioRoutingDeps(): void {
    deps = DEFAULT_DEPS;
}

/** The installation behind the job's provider model, through the shared ≤60 s cache. */
async function modelView(payload: HydratedJobPayload): Promise<RuntimeModelView> {
    const client = deps.descriptors();
    if (!client) {
        throw new SageMakerNotConfiguredError(
            `${RUNTIME_TABLE_ENV} is unset, so the internal-sagemaker transport cannot read ` +
                "the model's runtime descriptor.",
        );
    }
    const view = await client.byProviderModelId(payload.providerModelId);
    if (!view) {
        throw new ModelUnavailableError(
            `Runtime model '${payload.providerModelId}' is not installed`,
            { providerModelId: payload.providerModelId, blockingStatus: 'not_installed' },
        );
    }
    return view;
}

/**
 * The target descriptor of the Deployment the handle is pinned to.
 *
 * Fails the job (never reroutes) when the pinned Deployment is gone: the request was
 * accepted there, and no call to any other Deployment is allowed after acceptance.
 */
async function pinnedTarget(
    payload: HydratedJobPayload,
    handle: ProviderInvocationHandle,
): Promise<TargetDescriptor> {
    const routing = handle.routing;
    if (!routing) {
        throw new AudioAnalysisFailedError(
            `Inference '${handle.invocationArn}' carries no pinned Deployment; it cannot be resumed.`,
        );
    }
    const view = await modelView(payload);
    const target = view.deployments.find((d) => d.deploymentId === routing.deploymentId)?.targetDescriptor;
    if (!target) {
        throw new AudioAnalysisFailedError(
            `The job is pinned to Deployment ${routing.deploymentId}, which no longer has a ` +
                'target descriptor; the accepted inference cannot be read.',
        );
    }
    return target;
}

/** Where SageMaker put this inference's result (and failure), from the persisted handle. */
function locationsFor(handle: ProviderInvocationHandle, entry: SageMakerEndpointEntry, jobId: string) {
    // Use the locations SageMaker ASSIGNED, carried on the persisted handle — do not
    // re-derive them from the inference id.
    //
    // SageMaker does not name the response object after the InferenceId the caller
    // supplied. It picks its own: a request staged as `async-input/dda89597-….json`
    // with `InferenceId: dda89597-…` had its response written to
    // `async-output/93c9c009-….out`. Re-deriving therefore polls a key that never
    // appears, and since "no object yet" is the legitimate still-running answer, the
    // job does not fail — it polls to the deadline while the endpoint has already
    // succeeded. Observed exactly so: the container logged "Inference request
    // succeeded" at 22:27:53 and the job was still `processing` at 22:43.
    const inferenceId = handle.invocationArn;
    const outputLocation = handle.outputS3Uri;
    // The failure object shares SageMaker's assigned id with the output object, so
    // its name comes from the same place rather than from the inference id. The
    // submission always persists `outputS3Uri` (SageMaker's `OutputLocation`, or the
    // same derived form when SageMaker omits it), so the derived form here only
    // guards a handle whose field is empty.
    const assignedName = outputLocation ? outputLocation.split('/').pop() : '';
    return {
        outputLocation:
            outputLocation || `${entry.outputPrefix.replace(/\/$/, '')}/${inferenceId}.out`,
        failureLocation: failureLocationFor(entry.failurePrefix, assignedName || `${inferenceId}.out`),
        resultPrefix: `${entry.outputPrefix.replace(/\/$/, '')}/results/${jobId}/`,
    };
}

/** What the request names, validated BEFORE anything is routed or pinned. */
interface PreparedRequest {
    input: { audioUri: string; regions?: Array<{ startMs: number; endMs: number }>; stemsManifestUri?: string };
    options?: Record<string, unknown>;
}

/** The pinned Deployment a pickup ran against, for messages, the result and pricing. */
interface Pinned {
    entry: SageMakerEndpointEntry;
    routing: HandleRouting;
}

/** A SageMaker asynchronous endpoint as a provider task. */
function sagemakerTask(
    payload: HydratedJobPayload,
    mode: Mode,
    request: PreparedRequest,
    pinned: { current?: Pinned },
): ProviderTaskAdapter<Succeeded, Succeeded> {
    const endpointLabel = () => pinned.current?.entry.endpointName ?? '(not routed)';
    return {
        name: 'sagemaker-async',
        units: 1,
        webhook: 'none',
        policy: {
            // Start and park: minutes of GPU wall clock plus a scale-to-zero start.
            inlineWaitMs: 0,
            resumeWaitMs: 0,
            backoff: { startMs: 5_000, maxMs: 15_000, growth: 1.5 },
            pollDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
            throttleDelaySeconds: AUDIO_REQUEUE_DELAY_SECONDS,
            maxPickups: AUDIO_MAX_POLL_ATTEMPTS,
            tailReserveMs: 45_000,
        },
        async start() {
            const view = await modelView(payload);
            const context = await deps.routeContext(payload);
            const result = await submitPinned({
                chooser: deps.chooser,
                view,
                idempotencyKey: payload.jobId,
                store: deps.pinStore(payload),
                submit: (decision) => submit(payload, decision.target, mode, request),
                acceptanceOf: sagemakerAcceptanceOf,
                ...(context ? { context } : {}),
            });
            const routing: HandleRouting = {
                deploymentId: result.routing.deploymentId,
                locationId: result.routing.locationId,
                driverId: result.routing.driverId,
                driverVersion: result.routing.driverVersion,
                routingDecisionId: result.routing.routingDecisionId,
            };
            pinned.current = { entry: endpointFromTarget(result.decision.target), routing };
            return { state: 'started', handle: { ...result.handle, routing } };
        },
        async check(handle) {
            const entry = endpointFromTarget(await pinnedTarget(payload, handle));
            pinned.current = { entry, routing: handle.routing! };
            const poll = await pollAsyncInference(locationsFor(handle, entry, payload.jobId));
            if (poll.status === 'failed') return { state: 'failed', reason: poll.reason };
            if (poll.status === 'pending') return { state: 'pending', status: 'pending' };
            return {
                state: 'done',
                result: {
                    resultUri: poll.resultUri,
                    ...(poll.summary ? { summary: poll.summary } : {}),
                },
            };
        },
        classify: (error) =>
            isThrottlingError(error) || (error instanceof SageMakerInvocationError && error.throttled)
                ? { kind: 'throttled' }
                : { kind: 'fatal' },
        combine: ([result]) => result!,
        failure: ([first]) =>
            new AudioAnalysisFailedError(
                `${mode} failed on endpoint '${endpointLabel()}': ${first!.reason}`,
            ),
        // A bound, not a timeout guess: past this the endpoint is not slow, it is
        // stuck, and the job's own deadline is derived from this same number.
        timeout: () =>
            new AudioAnalysisFailedError(
                `${mode} did not complete within ${AUDIO_MAX_POLL_ATTEMPTS} polls ` +
                    `(~${Math.round(
                        (AUDIO_MAX_POLL_ATTEMPTS * AUDIO_REQUEUE_DELAY_SECONDS) / 60,
                    )} minutes) on endpoint '${endpointLabel()}'.`,
            ),
    };
}

/**
 * Run one pickup of an audio-analysis job.
 *
 * @param mode Which capability this is, used only for the request contract and
 *   log/metric labels — the transport is identical for both.
 * @param step The pickup's time budget and a way to save handles mid-pickup. The
 *   AudioShake branch needs both: its copies must stop short of the Lambda's end,
 *   and a task id must be saved the moment AudioShake accepts it.
 */
export async function processAudioAnalysis(
    payload: HydratedJobPayload,
    providerInvocations: ProviderInvocationHandle[],
    pollAttempts: number,
    mode: Mode,
    step: Pick<TaskStepContext, 'remainingMs' | 'persistHandles'> = { remainingMs: 15 * 60_000 },
): Promise<AudioOutcome> {
    // AudioShake serves the same job type with the same pending/done contract, but it
    // is a SaaS task fetched by URL, not an in-account endpoint — nothing below applies.
    if (payload.provider === 'audioshake') {
        if (mode !== 'audio-separate') {
            // Refused rather than sent down the separation path: a structure result
            // has a different contract, and AudioShake has no structure model.
            throw new AudioShakeApiError(
                `AudioShake does not serve mode '${mode}'; only 'audio-separate' is wired for it`,
                { statusCode: 422, retryable: false, code: 'AUDIOSHAKE_MODE_UNSUPPORTED' },
            );
        }
        return processAudioShakeSeparation(payload, providerInvocations, pollAttempts, step);
    }

    // Validated before anything is routed or pinned: a request that cannot succeed must
    // not occupy a Deployment decision.
    const request = prepareRequest(payload, mode);
    const pinned: { current?: Pinned } = {};
    const outcome = await runProviderTask(sagemakerTask(payload, mode, request, pinned), payload, {
        providerInvocations,
        pollAttempts,
        ...step,
    });
    if (outcome.state === 'pending') {
        return {
            outcome: 'pending',
            providerInvocations: outcome.providerInvocations,
            requeueDelaySeconds: outcome.requeueDelaySeconds,
        };
    }

    const handle = outcome.providerInvocations[0]!;
    const current =
        pinned.current ?? {
            entry: endpointFromTarget(await pinnedTarget(payload, handle)),
            routing: handle.routing!,
        };
    const entry = current.entry;
    // Wall clock across every pickup is the billable quantity for a scale-to-zero
    // endpoint. Derived from the poll count rather than a submission timestamp,
    // which the job payload does not carry: each pickup is one requeue delay apart,
    // so `pollAttempts × delay` is the elapsed time to within one delay. Deliberately
    // approximate and deliberately visible as such — internal models are unpriced, so
    // this quantity exists to be *measured* for later operator-override pricing and
    // for the real-time-factor efficiency metric, not to bill against today.
    // The container's own measurement when it reports one (MOSS: seconds it held the
    // GPU). Otherwise only the poll estimate exists, which is wall clock across every
    // pickup INCLUDING time queued behind other jobs (six queued MOSS jobs measured
    // 7,440 s against ~1,220 s of GPU work) — kept as the recorded quantity, but marked
    // incomplete so it is never priced as though it were the billable total.
    const polledSeconds = pollAttempts * AUDIO_REQUEUE_DELAY_SECONDS;
    const reported = outcome.output.summary?.computeSeconds;
    const containerMeasured =
        typeof reported === 'number' && Number.isFinite(reported) && reported >= 0;
    const computeSeconds = containerMeasured ? reported : polledSeconds;
    const incomplete: UsageUnit[] = containerMeasured ? [] : ['computeSeconds'];
    logger.info('Audio task completed', {
        mode,
        jobId: payload.jobId,
        endpointName: entry.endpointName,
        resultUri: outcome.output.resultUri,
        computeSeconds,
        pollAttempts,
    });

    // The pinned Deployment and the billing facts it ran on: instance type and
    // region come from THIS Deployment, which can differ per location.
    const serving = await resolveServingInstance(entry);
    const provider = {
        endpointName: entry.endpointName,
        inferenceId: handle.invocationArn,
        deploymentId: current.routing.deploymentId,
        locationId: current.routing.locationId,
        ...(serving.instanceType ? { instanceType: serving.instanceType } : {}),
        ...(entry.billing.region ? { region: entry.billing.region } : {}),
    };

    // Transcription returns the I2 envelope the Models Service transcription path
    // carries: a pointer to the canonical document in S3 (`output.transcriptUri`) plus
    // the small summary the container acked, never inline segments — a long transcript
    // would breach DynamoDB's item limit, the same reason separation returns a URI.
    if (mode === 'audio-transcribe') {
        return {
            outcome: 'done',
            result: buildTranscriptionResult(outcome.output, provider),
            // `computeSeconds` is always measured; `audioSeconds` only when the
            // container reported it in its summary, so cost can be measured per audio
            // hour without inventing a duration the model did not state.
            usage: transcriptionUsage(outcome.output.summary, computeSeconds),
            incomplete,
            ...(serving.priced ? { pricedInstance: serving.priced } : {}),

            providerInvocations: [{ ...handle, status: 'Completed' }],
        };
    }

    return {
        outcome: 'done',
        result: {
            resultUri: outcome.output.resultUri,
            summary: outcome.output.summary ?? {},
            provider,
        },
        // `computeSeconds` only. Internal models are unpriced by design, so this is
        // the measured quantity an operator-override rate can price later; claiming
        // token counts for a GPU separation run would be inventing them.
        usage: { computeSeconds },
        incomplete,
        ...(serving.priced ? { pricedInstance: serving.priced } : {}),

        providerInvocations: [{ ...handle, status: 'Completed' }],
    };
}

/**
 * Shape the SageMaker async result into the I2 transcription envelope.
 *
 * The container's ack `summary` carries `{status, segmentCount, speakerCount,
 * audioSeconds, incompleteReason, language}` (an INCOMPLETE run is still a COMPLETED
 * ack). The segments live in the canonical document at `transcriptUri`, never inline.
 * Every field is read defensively because the summary is model output that crossed an
 * S3 boundary — a missing field becomes null/absent rather than a thrown error, so a
 * terse ack still yields a readable result rather than failing a healthy job.
 */
function buildTranscriptionResult(
    output: Succeeded,
    provider: Record<string, string>,
): Record<string, unknown> {
    const summary = output.summary ?? {};
    const str = (v: unknown): string | null => (typeof v === 'string' && v ? v : null);
    const int = (v: unknown): number | null =>
        typeof v === 'number' && Number.isInteger(v) && v >= 0 ? v : null;
    return {
        output: {
            transcriptUri: output.resultUri,
            status: str(summary.status) ?? 'complete',
            language: str(summary.language),
            segmentCount: int(summary.segmentCount),
            speakerCount: int(summary.speakerCount),
            incompleteReason: str(summary.incompleteReason),
            // MOSS diarizes natively inside the transcription pass; the only
            // transcription model on this transport does, so the flag is true. It is
            // read from the summary when present so a future non-diarizing model on
            // this transport reports itself honestly.
            diarized: typeof summary.diarized === 'boolean' ? summary.diarized : true,
        },
        resultUri: output.resultUri,
        summary,
        provider,
    };
}

/** Usage for a transcription: compute seconds always, audio seconds when acked. */
function transcriptionUsage(
    summary: Record<string, unknown> | undefined,
    computeSeconds: number,
): UsageQuantities {
    const audioSeconds = summary?.audioSeconds;
    if (typeof audioSeconds === 'number' && Number.isFinite(audioSeconds) && audioSeconds > 0) {
        return { computeSeconds, audioSeconds };
    }
    return { computeSeconds };
}

/** Read and validate the stored request for this mode (no routing, no I/O). */
function prepareRequest(payload: HydratedJobPayload, mode: Mode): PreparedRequest {
    const request = storedRequest(payload);
    // `audio-transcribe` names the s3:// input `audioS3Uri` (it is handed alongside a
    // presigned `audioUrl` the internal transport ignores); separation/structure use
    // `audioUri`. Accept either so one submit path serves all three.
    const audioUri =
        mode === 'audio-transcribe'
            ? (request.input?.audioS3Uri ?? request.input?.audioUri)
            : request.input?.audioUri;
    if (!audioUri) {
        // A caller error surfaced at execution rather than submission: the enqueue
        // path validates the request schema, which makes the audio URI optional
        // because it is per-mode. Reported as a request error so the runner marks
        // the job failed instead of retrying a request that cannot succeed.
        const field = mode === 'audio-transcribe' ? 'input.audioS3Uri' : 'input.audioUri';
        throw new SageMakerRequestError(
            `mode '${mode}' requires ${field} (an s3:// URI of the normalized ` +
                'analysis master).',
        );
    }

    // Options differ by mode. Transcription carries the additive
    // `audio.model-request.v1` options (language / profile / maxNewTokens), built here
    // and only for the keys actually present so the request stays minimal and a
    // container ignores nothing it did not need to parse. Separation/structure pass the
    // request's own `options` through unchanged.
    return {
        input: {
            audioUri,
            regions: request.input?.regions,
            stemsManifestUri:
                mode === 'audio-structure' ? request.input?.stemsManifestUri : undefined,
        },
        options: mode === 'audio-transcribe' ? transcribeOptions(request) : request.options,
    };
}

/** Submit to one Deployment's endpoint (the decision `submitPinned` made). */
async function submit(
    payload: HydratedJobPayload,
    target: TargetDescriptor,
    mode: Mode,
    request: PreparedRequest,
): Promise<ProviderInvocationHandle> {
    const submission = await submitAsyncInference({
        target,
        tenantId: payload.tenantId,
        jobId: payload.jobId,
        input: request.input,
        options: request.options,
    });

    logger.info('Audio task submitted', {
        mode,
        jobId: payload.jobId,
        deploymentId: target.deploymentId,
        endpointName: submission.endpointName,
        inferenceId: submission.inferenceId,
        regions: request.input.regions?.length ?? 0,
        reusesStems: Boolean(request.input.stemsManifestUri),
    });

    return {
        itemIndex: 0,
        itemId: payload.jobId,
        // The inference id is the correlation handle; the output URI is the
        // location SageMaker ASSIGNED, which cannot be recomputed from that id and
        // so has to be carried here.
        invocationArn: submission.inferenceId,
        outputS3Uri: submission.outputLocation,
        status: 'InProgress',
    };
}

/**
 * Build the `audio.model-request.v1` options for a transcription call.
 *
 * Only the keys actually present are included — language/profile/maxNewTokens are all
 * optional and additive — so a request carries nothing a container must parse to
 * ignore. Read from `input` (where the invoke schema puts `language`) with `options`
 * as a fallback for the additive fields a future schema revision may place there.
 */
function transcribeOptions(request: StoredAudioRequest): Record<string, unknown> | undefined {
    const opts: Record<string, unknown> = {};
    const language = request.input?.language ?? request.options?.language;
    if (typeof language === 'string' && language) opts.language = language;
    const profile = request.input?.profile ?? request.options?.profile;
    if (typeof profile === 'string' && profile) opts.profile = profile;
    const maxNewTokens = request.input?.maxNewTokens ?? request.options?.maxNewTokens;
    if (typeof maxNewTokens === 'number' && Number.isInteger(maxNewTokens) && maxNewTokens > 0) {
        opts.maxNewTokens = maxNewTokens;
    }
    return Object.keys(opts).length > 0 ? opts : undefined;
}
