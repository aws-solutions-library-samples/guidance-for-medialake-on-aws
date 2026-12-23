/**
 * The fit check — can this prompt run on this model, and what adapts?
 *
 * One pure function classifies a compile result against a catalog model as
 * `works`, `works_with_adaptations` (each adaptation listed) or `cannot_run` (with
 * the reason). The SAME function runs in the invocation path, so what the check
 * predicts on the canvas or in the playground is what the run does.
 *
 * The rules, one per row:
 *
 * | Situation | Result |
 * |---|---|
 * | model lacks a required input modality; cannot produce `produces`; the run supplies more media of a purpose than the model accepts per request, or fewer than `count.min`; the definitions exceed the pass ceiling; `strict` without native structured output; a needed library resource is missing or failed | `cannot_run` |
 * | setting unsupported by the model | dropped; adaptation |
 * | numeric setting beyond the model's range (`maxTokens`, `count`, `duration`) | clamped; adaptation. Media is never clamped |
 * | caching prefix shorter than the model's minimum | boundary skipped; adaptation |
 * | structured output not native | best effort (prompt-instructed + validation); adaptation |
 * | caching or inline references unsupported | ignored / attached by purpose; adaptation |
 * | model's media limits unknown | `unchecked` warning |
 *
 * Adaptations WITHIN one model family (`metadata.family`) are recorded on the
 * invocation but not shown as warnings; across families they are shown
 * (`adaptation.shown`).
 *
 * Pure TypeScript — NO AWS SDK imports.
 *
 */

import type { ModelCapabilities, ModelMediaInput, ResolvedModel } from './models.js';
import type { CompileResult, PromptSettings } from './prompt-ir.js';
import { mediaParts } from './prompt-ir.js';

export type FitVerdict = 'works' | 'works_with_adaptations' | 'cannot_run';

export type AdaptationKind =
    | 'setting_dropped'
    | 'setting_clamped'
    | 'cache_skipped'
    | 'cache_ignored'
    | 'structured_output_best_effort'
    | 'inline_references_attached'
    | 'reasoning_effort_ignored';

export interface Adaptation {
    kind: AdaptationKind;
    message: string;
    /** The setting or feature the adaptation concerns. */
    field?: string;
    /** The value after clamping, when `kind` is `setting_clamped`. */
    value?: unknown;
    /** False when the adaptation is routine within the model's family. */
    shown: boolean;
}

export interface FitWarning {
    code: 'unchecked';
    message: string;
}

export interface FitResult {
    verdict: FitVerdict;
    /** Present on `cannot_run`. */
    reason?: string;
    adaptations: Adaptation[];
    warnings: FitWarning[];
    /** The settings after dropping the unsupported ones and clamping the rest. */
    settings: PromptSettings;
    /** Neutral setting names the model does not accept (recorded on the invocation). */
    droppedSettings: string[];
    /** Whether the translator should emit cache boundaries for this run. */
    useCacheBoundaries: boolean;
    /** Whether structured output is enforced natively (`true`) or by instruction + validation. */
    nativeStructuredOutput: boolean;
}

export interface FitOptions {
    /** The deploy pass ceiling. */
    maxPassCount: number;
    /** Media counts the run actually supplies, purpose → count (from the compiled IR). */
    suppliedMediaByPurpose?: Record<string, number>;
    /** The family of the model the prompt recommends; adaptations within it are not shown. */
    recommendedFamily?: string | null;
    /** Reference-library resources that are missing or failed, named for the message. */
    missingLibraryResources?: string[];
}

/** Neutral settings every chat model is assumed to take when the catalog says nothing. */
const TEXT_MODEL_SETTINGS = ['temperature', 'maxTokens'];

/** Which `produces` an output modality list can satisfy. */
function canProduce(model: ResolvedModel, produces: CompileResult['produces']): boolean {
    const outputs = model.outputModalities.map((m) => m.toLowerCase());
    if (outputs.length === 0) return true; // under-described catalog entry: the provider decides
    if (produces === 'json') return outputs.includes('text') || outputs.includes('json');
    return outputs.includes(produces);
}

function supportedSettings(caps: ModelCapabilities | undefined, model: ResolvedModel): Set<string> | null {
    if (caps?.settings) return new Set(caps.settings);
    const outputs = model.outputModalities.map((m) => m.toLowerCase());
    // A text model with no declaration takes the two universal settings; a generation
    // model with none is unknown, and we let the adapter decide (no drops).
    if (outputs.length === 0 || outputs.includes('text')) return new Set(TEXT_MODEL_SETTINGS);
    return null;
}

function mediaInputFor(inputs: ModelMediaInput[], purpose: string): ModelMediaInput | undefined {
    return inputs.find((i) => i.purpose === purpose);
}

/** Classify `compiled` against `model`. */
export function checkFit(compiled: CompileResult, model: ResolvedModel, options: FitOptions): FitResult {
    const caps = model.metadata?.capabilities;
    const family = model.metadata?.family ?? null;
    const sameFamily = Boolean(options.recommendedFamily && family && options.recommendedFamily === family);
    const adaptations: Adaptation[] = [];
    const warnings: FitWarning[] = [];
    const settings: PromptSettings = { ...compiled.settings };
    const dropped: string[] = [];
    const label = `${model.providerId}/${model.providerModelId}`;

    const fail = (reason: string): FitResult => ({
        verdict: 'cannot_run',
        reason,
        adaptations,
        warnings,
        settings,
        droppedSettings: dropped,
        useCacheBoundaries: false,
        nativeStructuredOutput: false,
    });

    // ── cannot run ─────────────────────────────────────────────────────
    const inputs = model.inputModalities.map((m) => m.toLowerCase());
    for (const modality of compiled.needs.inputModalities) {
        if (inputs.length > 0 && !inputs.includes(modality)) {
            return fail(`${label} does not accept ${modality} input, which this prompt needs`);
        }
    }
    if (compiled.promptType === 'standard' && !canProduce(model, compiled.produces)) {
        return fail(`${label} cannot produce ${compiled.produces}`);
    }
    if (compiled.needs.segmentation && compiled.needs.passCount > options.maxPassCount) {
        return fail(
            `the prompt's ${compiled.needs.passCount} definitions are each a full pass over the media; ` +
                `the ceiling is ${options.maxPassCount}`,
        );
    }
    if (compiled.output?.strict && !caps?.structuredOutput) {
        return fail(`the prompt requires strict structured output and ${label} has no native structured output`);
    }
    if (options.missingLibraryResources?.length) {
        return fail(`prepare ${options.missingLibraryResources.join(', ')} for ${model.providerId} first`);
    }

    // Media limits: never clamped. Unknown limits → unchecked.
    const supplied = options.suppliedMediaByPurpose ?? countSuppliedMedia(compiled);
    if (caps?.mediaInputs) {
        for (const [purpose, count] of Object.entries(supplied)) {
            const limit = mediaInputFor(caps.mediaInputs, purpose);
            if (!limit) {
                if (count > 0) return fail(`${label} does not take ${purpose} media`);
                continue;
            }
            if (count > limit.max) {
                return fail(`prompt supplies ${count} ${purpose} images; ${label} accepts at most ${limit.max}`);
            }
            if (count < limit.min) {
                return fail(`${label} needs at least ${limit.min} ${purpose} media; the run supplies ${count}`);
            }
        }
    } else if (Object.values(supplied).some((n) => n > 0)) {
        warnings.push({
            code: 'unchecked',
            message: `${label} declares no media limits; the provider will decide at run time`,
        });
    }

    // ── adaptations ────────────────────────────────────────────────────
    const accepted = supportedSettings(caps, model);
    if (accepted) {
        for (const [name, value] of Object.entries(settings)) {
            if (value === null || value === undefined) continue;
            if (!accepted.has(name)) {
                delete (settings as Record<string, unknown>)[name];
                dropped.push(name);
                adaptations.push({
                    kind: name === 'reasoningEffort' ? 'reasoning_effort_ignored' : 'setting_dropped',
                    field: name,
                    message: `${name} is not supported by ${label}; ignored`,
                    shown: !sameFamily,
                });
            }
        }
    }
    if (settings.reasoningEffort && caps && caps.reasoningEffort === false && !dropped.includes('reasoningEffort')) {
        delete settings.reasoningEffort;
        dropped.push('reasoningEffort');
        adaptations.push({
            kind: 'reasoning_effort_ignored',
            field: 'reasoningEffort',
            message: `reasoning effort is not supported by ${label}; ignored`,
            shown: !sameFamily,
        });
    }

    const clamp = (field: 'maxTokens' | 'count' | 'duration', limit: number | undefined) => {
        const value = settings[field];
        if (limit === undefined || typeof value !== 'number' || value <= limit) return;
        settings[field] = limit;
        adaptations.push({
            kind: 'setting_clamped',
            field,
            value: limit,
            message: `${field} ${value} is above ${label}'s limit; clamped to ${limit}`,
            shown: !sameFamily,
        });
    };
    clamp('maxTokens', caps?.limits?.maxTokens ?? model.metadata?.maxOutputTokens);
    clamp('count', caps?.limits?.maxOutputCount);
    clamp('duration', caps?.limits?.maxDurationSeconds);

    let nativeStructuredOutput = true;
    if (compiled.needs.jsonOutput && compiled.output && !compiled.output.strict && !caps?.structuredOutput) {
        nativeStructuredOutput = false;
        adaptations.push({
            kind: 'structured_output_best_effort',
            message: `${label} has no native structured output; the schema is instructed in the prompt and the answer validated`,
            shown: !sameFamily,
        });
    }
    if (!caps?.structuredOutput) nativeStructuredOutput = false;

    const hasBoundary = compiled.ir.messages.some((m) =>
        m.parts.some((p) => p.type === 'text' && p.cacheBoundary),
    );
    let useCacheBoundaries = false;
    if (hasBoundary) {
        const caching = caps?.promptCaching ?? {
            // No declaration: trust the provider protocol (Bedrock has cache points).
            supported: model.providerId === 'bedrock',
        };
        if (!caching.supported) {
            adaptations.push({
                kind: 'cache_ignored',
                message: `${label} has no prompt caching; cache boundaries are ignored`,
                shown: false, // never a quality concern
            });
        } else if (caching.minPrefixTokens && compiled.estimatedTokens < caching.minPrefixTokens) {
            adaptations.push({
                kind: 'cache_skipped',
                message: `the cached prefix is shorter than ${label}'s minimum of ${caching.minPrefixTokens} tokens; boundary skipped`,
                shown: false,
            });
        } else {
            useCacheBoundaries = true;
        }
    }

    if (compiled.needs.inlineReferences && caps?.mediaInputs) {
        const anyInline = caps.mediaInputs.some((i) => i.inlineReference);
        if (!anyInline) {
            adaptations.push({
                kind: 'inline_references_attached',
                message: `${label} has no inline media references; media is attached by purpose`,
                shown: !sameFamily,
            });
        }
    }

    return {
        verdict: adaptations.length ? 'works_with_adaptations' : 'works',
        adaptations,
        warnings,
        settings,
        droppedSettings: dropped,
        useCacheBoundaries,
        nativeStructuredOutput,
    };
}

/** purpose → number of media items the compiled IR carries. */
export function countSuppliedMedia(compiled: CompileResult): Record<string, number> {
    const counts: Record<string, number> = {};
    for (const part of mediaParts(compiled.ir)) {
        const purpose = part.purpose ?? 'context';
        counts[purpose] = (counts[purpose] ?? 0) + 1;
    }
    for (const definition of compiled.segmentation?.definitions ?? []) {
        if (definition.referenceImages.length) {
            counts.reference = (counts.reference ?? 0) + definition.referenceImages.length;
        }
    }
    return counts;
}

/**
 * Merge the prompt's settings with the caller's: a node or caller value ALWAYS
 * overrides a prompt default. `null` from the caller clears a default.
 */
export function mergeSettings(
    promptDefaults: PromptSettings,
    callerValues: Partial<PromptSettings> | undefined,
): PromptSettings {
    const merged: PromptSettings = { ...promptDefaults };
    for (const [key, value] of Object.entries(callerValues ?? {})) {
        if (value === undefined) continue;
        (merged as Record<string, unknown>)[key] = value;
    }
    return merged;
}
