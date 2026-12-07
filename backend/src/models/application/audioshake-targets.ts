/**
 * Enqueue-time checks for an AudioShake job: its mode, and for a separation every
 * stem it asks for, each as its own catalog row — for any other mode, that it asks
 * for none.
 *
 * Why this exists: AudioShake runs N stems as ONE task with N targets, and each
 * target is a different AudioShake model with its own catalog row — its own access
 * state, its own place in the tenant's policy, its own credit rate. The enqueue path
 * resolves and refuses only the model the request REFERENCES, so without this a
 * request for `vocals` with `stems: ['music']` would queue a job for a model the
 * account is not entitled to, and the caller would learn it minutes later from a
 * failed target — after AudioShake had billed the targets that ran. Every refusal
 * here happens before a job exists, with the error the referenced model would get.
 *
 * The checked targets are written back onto the stored request, so the worker
 * submits exactly what was checked here instead of re-reading the caller's input.
 *
 */

import type { InvokeRequest } from '../api/models.js';
import { NotFoundError, resolveModelReference } from '../domain/catalog-resolver.js';
import type { ModelPolicy, RequestContext, ResolvedModel } from '../domain/models.js';
import { ForbiddenError, validateModelPolicy } from '../domain/policy-checker.js';
import {
    InvocationInputError,
    ModelAccessRequiredError,
    ModelNotInvocableError,
    ModelRemovedError,
} from './errors.js';

/** The mode every AudioShake separation model is reached through. */
const SEPARATE_MODE = 'audio-separate';

/**
 * AudioShake's `residual` model: everything the task's OTHER targets leave out. Its
 * API refuses it as a task's only target, and beside any target's own
 * `residual: true` — both rules from its `POST /tasks` schema, checked here so the
 * whole task is not refused after the job was queued.
 */
const RESIDUAL_MODEL_ID = 'residual';

/** The only AudioShake model that takes a speaker count. */
const MULTI_VOICE_MODEL_ID = 'multi_voice';

/** One task target, as checked here and as the worker submits it. */
export interface AudioShakeTarget {
    /** The AudioShake model id, which is also the catalog row `audioshake/<id>`. */
    id: string;
    /** Also return what the target leaves out. */
    residual?: boolean;
    /** A speaker-count hint; `multi_voice` only. */
    numSpeakers?: number;
}

type StemInput = NonNullable<InvokeRequest['input']['stems']>[number];

/** The fields of the stored `/invoke` request read here. */
interface StoredRequest {
    mode?: string;
    input?: { stems?: StemInput[] };
}

export interface PrepareAudioShakeRequestArgs {
    ctx: RequestContext;
    /**
     * The model the request references: resolved, and already refused as the enqueue
     * path refuses any model (removed, not invocable, gated, tenant policy).
     */
    model: ResolvedModel;
    /** The reference as the caller wrote it, for messages. */
    modelLabel: string;
    /** The tenant's model policy, as read for the referenced model. */
    policy: ModelPolicy | null;
    /** What the job will store: `{ request, caller }` from `/invoke`, or a bare request. */
    requestPayload: Record<string, unknown>;
}

/**
 * Check an AudioShake job before it is queued, and return the payload to store.
 *
 * @returns for a separation, a copy whose `input.stems` is the checked target list —
 *   the request's stems in object form, or the referenced model alone when it named
 *   none; for any other mode, the payload unchanged
 * @throws {InvocationInputError} the mode is not the catalog row's; `input.stems` was
 *   sent with a mode other than `audio-separate`; a stem is not in the catalog, is not
 *   a separation model, or breaks AudioShake's target rules
 * @throws {ModelRemovedError | ModelNotInvocableError | ModelAccessRequiredError} a
 *   stem's row is removed, not invocable by Media Lake, or gated by AudioShake
 * @throws {ForbiddenError} the tenant's policy refuses a stem
 */
export async function prepareAudioShakeRequest(
    args: PrepareAudioShakeRequestArgs,
): Promise<Record<string, unknown>> {
    const request = storedRequestOf(args.requestPayload);
    assertModeMatchesRow(args.model, args.modelLabel, request.mode);
    if (request.mode !== SEPARATE_MODE) {
        assertNoStems(args.model, request);
        return args.requestPayload;
    }

    const targets = request.input?.stems?.map(normaliseStem) ?? [
        { id: args.model.providerModelId },
    ];
    assertTargetRules(targets);
    await assertTargetsInvocable(args, targets);
    return withStems(args.requestPayload, targets);
}

/**
 * The request must use the mode the catalog row names.
 *
 * AudioShake's models share one transport but not one result contract: a stem model
 * returns audio files, `diarization` returns speaker turns. The mode selects the
 * processor and the result normaliser, so a model reached through any other mode is
 * sent down a path built for a different contract — refused deep in the worker at
 * best, a result nothing downstream can read at worst. A row with no mode has no
 * known contract and is refused whatever was sent.
 */
function assertModeMatchesRow(model: ResolvedModel, label: string, mode: string | undefined): void {
    const rowMode = model.audioAnalysis?.mode;
    if (rowMode && mode === rowMode) return;
    const concrete = `${model.providerId}/${model.providerModelId}`;
    const named = concrete === label ? `'${concrete}'` : `'${concrete}' (referenced as '${label}')`;
    const sent = mode ? `mode '${mode}'` : 'no mode';
    throw new InvocationInputError(
        rowMode
            ? `AudioShake model ${named} is invoked with mode '${rowMode}', ` +
                  `but the request sent ${sent}.`
            : `AudioShake model ${named} has no Media Lake mode in the catalog, so it cannot be ` +
                  `invoked (the request sent ${sent}). Run Sync models on the AudioShake provider.`,
    );
}

/**
 * Stems are a separation option. Every other AudioShake mode runs a task with exactly
 * one target — the referenced model — so a stem list there could only be dropped
 * without a word, and the caller would read a result that ignored what it asked for.
 * Refused here, before a job exists; the worker refuses it too
 * (`AUDIOSHAKE_STEMS_UNSUPPORTED`). An empty list asks for nothing and passes.
 */
function assertNoStems(model: ResolvedModel, request: StoredRequest): void {
    const stems: unknown = request.input?.stems;
    if (stems === undefined || stems === null || (Array.isArray(stems) && stems.length === 0)) return;
    throw new InvocationInputError(
        `input.stems is an '${SEPARATE_MODE}' option: AudioShake model ` +
            `'${model.providerId}/${model.providerModelId}' runs mode '${request.mode}' with exactly ` +
            'one target, the referenced model. Send the request without stems.',
    );
}

/** A stem in the object form the worker submits; options appear only when given. */
function normaliseStem(stem: StemInput): AudioShakeTarget {
    if (typeof stem === 'string') return { id: stem };
    return {
        id: stem.id,
        ...(stem.residual !== undefined ? { residual: stem.residual } : {}),
        ...(stem.numSpeakers !== undefined ? { numSpeakers: stem.numSpeakers } : {}),
    };
}

/** AudioShake's own rules for a task's targets; it would refuse the whole task. */
function assertTargetRules(targets: readonly AudioShakeTarget[]): void {
    for (const target of targets) {
        if (target.numSpeakers !== undefined && target.id !== MULTI_VOICE_MODEL_ID) {
            throw new InvocationInputError(
                `Stem '${target.id}' does not take numSpeakers: only AudioShake's ` +
                    `'${MULTI_VOICE_MODEL_ID}' model counts speakers.`,
            );
        }
    }
    if (!targets.some((target) => target.id === RESIDUAL_MODEL_ID)) return;
    if (targets.length < 2) {
        throw new InvocationInputError(
            `The '${RESIDUAL_MODEL_ID}' stem is everything the task's other stems leave out, ` +
                'so it needs at least one other stem.',
        );
    }
    const flagged = targets.find((target) => target.residual === true);
    if (flagged) {
        throw new InvocationInputError(
            `The '${RESIDUAL_MODEL_ID}' stem cannot be combined with residual: true on stem ` +
                `'${flagged.id}'; AudioShake accepts one or the other.`,
        );
    }
}

/**
 * Refuse any stem whose catalog row could not run, as the referenced model would be.
 *
 * Rows are read in parallel and judged in the caller's order, so the refusal names
 * the first stem listed rather than whichever read finished first.
 */
async function assertTargetsInvocable(
    args: PrepareAudioShakeRequestArgs,
    targets: readonly AudioShakeTarget[],
): Promise<void> {
    const rows = await Promise.all(targets.map((target) => targetRow(args, target.id)));
    targets.forEach((target, index) => {
        const row = rows[index];
        const label = `audioshake/${target.id}`;
        if (!row) {
            throw new InvocationInputError(
                `Stem '${target.id}' is not an AudioShake model in this tenant's catalog (no ` +
                    `'${label}'). Check the id, or run Sync models on the AudioShake provider.`,
            );
        }
        if (row.status === 'removed') throw new ModelRemovedError(label);
        if (row.unsupportedReason) throw new ModelNotInvocableError(label, row.unsupportedReason);
        if (row.access === 'request_access') {
            throw new ModelAccessRequiredError(label, row.providerId);
        }
        const rowMode = row.audioAnalysis?.mode;
        if (rowMode !== SEPARATE_MODE) {
            const reached = rowMode ? `mode '${rowMode}'` : 'no Media Lake mode';
            throw new InvocationInputError(
                `Stem '${target.id}' is not a separation model: '${label}' is invoked with ` +
                    `${reached}, not '${SEPARATE_MODE}'.`,
            );
        }
        assertAllowedByPolicy(args, row, target.id);
    });
}

/**
 * The stem's catalog row, read through the resolver the referenced model went through
 * — the same hydration, so every refusal reads the same facts. `null` only when no
 * such row exists; a failed read propagates, because reporting it as "not in the
 * catalog" would refuse a valid stem with the wrong fix.
 */
async function targetRow(
    args: PrepareAudioShakeRequestArgs,
    id: string,
): Promise<ResolvedModel | null> {
    // The referenced model IS this row, read moments ago.
    if (args.model.providerId === 'audioshake' && id === args.model.providerModelId) {
        return args.model;
    }
    try {
        return await resolveModelReference(
            { providerId: 'audioshake', providerModelId: id },
            args.ctx,
        );
    } catch (error) {
        if (error instanceof NotFoundError) return null;
        throw error;
    }
}

/**
 * The tenant's policy, applied to a stem as it was to the referenced model.
 *
 * Judged with the REQUEST's reference (`source`). The reachability rules — allow and
 * block lists, training eligibility — are about the model, so they judge the stem
 * itself. `requireNamedAlias` is about how the request chose its model, and a stem id
 * is not an alias and has none: judged as a direct reference, every stem would be
 * refused for a tenant that requires aliases, even when the request came through one.
 *
 * Re-raised naming the stem, with the same code: a bare `MODEL_NOT_ALLOWED` does not
 * say which of twenty stems the policy refused.
 */
function assertAllowedByPolicy(
    args: PrepareAudioShakeRequestArgs,
    row: ResolvedModel,
    id: string,
): void {
    try {
        validateModelPolicy(args.policy, { ...row, source: args.model.source });
    } catch (error) {
        if (error instanceof ForbiddenError) {
            throw new ForbiddenError(
                error.code,
                `Stem '${id}' is refused by this tenant's model policy: ${error.message}`,
            );
        }
        throw error;
    }
}

/** The `/invoke` request inside a stored payload: `{ request, caller }`, or bare. */
function storedRequestOf(requestPayload: Record<string, unknown>): StoredRequest {
    const inner = requestPayload.request;
    return (isRecord(inner) ? inner : requestPayload) as StoredRequest;
}

/** The payload with `input.stems` replaced by the checked targets; nothing else moves. */
function withStems(
    requestPayload: Record<string, unknown>,
    stems: AudioShakeTarget[],
): Record<string, unknown> {
    const wrapped = isRecord(requestPayload.request);
    const request = (wrapped ? requestPayload.request : requestPayload) as Record<string, unknown>;
    const input = isRecord(request.input) ? request.input : {};
    const checked = { ...request, input: { ...input, stems } };
    return wrapped ? { ...requestPayload, request: checked } : checked;
}

function isRecord(value: unknown): value is Record<string, unknown> {
    return typeof value === 'object' && value !== null && !Array.isArray(value);
}
