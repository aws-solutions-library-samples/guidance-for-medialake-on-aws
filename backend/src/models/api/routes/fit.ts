/**
 * POST /models/fit — can this prompt run on that model?
 *
 * The same check `executeInvocation` runs before a call, offered without the
 * call, so the canvas and the playground can answer on every model change and
 * the Prompts binding check can answer at pipeline save. Body:
 * `{ prompt: PromptRef, model: ModelReference }`. The prompt is compiled through
 * the Prompts service on the caller's behalf (a draft needs their edit
 * permission), the model resolved through the catalog, then the needs gate, the
 * cost gate and the fit check run in order. Nothing is invoked and nothing is
 * recorded.
 *
 * Answer: `{ verdict, reason?, adaptations, warnings, droppedSettings, model }`.
 * A `cannot_run` is a 200 with that verdict, not an error: the question was
 * answered. Only an unresolvable prompt or model is an error.
 */

import { errorResponse, jsonResponse } from '@medialake/utilities';
import { z } from 'zod';
import { toErrorOutcome } from '../../application/error-outcome.js';
import { AliasUnavailableError, coerceModelReference, resolveModelReference } from '../../domain/catalog-resolver.js';
import {
    buildDestinationProfile,
    checkCostGate,
    checkNeedsGate,
    GateError,
    maxPassCount,
} from '../../domain/destination-profile.js';
import { checkFit, countSuppliedMedia, type FitResult } from '../../domain/prompt-fit.js';
import { resolvePrompt } from '../../infra/prompt-resolver.js';
import { ModelReferenceSchema, PromptRefSchema } from '../models.js';
import type { RouteHandler } from '../router.js';
import { onBehalfOfFrom } from './invoke.js';

export const FitRequestSchema = z.object({
    prompt: PromptRefSchema,
    model: ModelReferenceSchema,
});
export type FitRequest = z.infer<typeof FitRequestSchema>;

export interface FitResponse {
    verdict: FitResult['verdict'];
    reason?: string;
    adaptations: { kind: string; message: string; field?: string; shown: boolean }[];
    warnings: FitResult['warnings'];
    droppedSettings: string[];
    model: { providerId: string; providerModelId: string; aliasId?: string };
    prompt: { promptId: string; version?: string; draft: boolean };
}

export const fit: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = FitRequestSchema.safeParse(body);
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid request body', undefined, details);
    }
    const request = parsed.data;
    const domainCtx = {
        tenantId: ctx.tenantId,
        userId: ctx.userId,
        correlationId: ctx.correlationId,
        onBehalfOf: onBehalfOfFrom(ctx),
    };

    try {
        const [compiled, model] = await Promise.all([
            resolvePrompt(request.prompt, domainCtx),
            resolveModelReference(coerceModelReference(request.model), domainCtx),
        ]);
        const modelOut = {
            providerId: model.providerId,
            providerModelId: model.providerModelId,
            ...(model.source?.kind === 'alias' ? { aliasId: model.source.aliasId } : {}),
        };
        const promptOut = {
            promptId: compiled.promptId,
            ...(compiled.version ? { version: String(compiled.version) } : {}),
            draft: Boolean(compiled.draft),
        };

        // The needs and cost gates refuse with a GateError on an invocation; here
        // the same refusal is the `cannot_run` verdict, with the gate's own words.
        let gated: string | null = null;
        try {
            checkNeedsGate(compiled.needs, buildDestinationProfile(model));
            checkCostGate(compiled.needs.passCount);
        } catch (error) {
            if (!(error instanceof GateError)) throw error;
            gated = error.message;
        }
        const result = checkFit(compiled, model, {
            maxPassCount: maxPassCount(),
            suppliedMediaByPurpose: countSuppliedMedia(compiled),
            recommendedFamily: null,
        });
        const response: FitResponse = {
            verdict: gated ? 'cannot_run' : result.verdict,
            ...(gated ? { reason: gated } : result.reason ? { reason: result.reason } : {}),
            adaptations: result.adaptations.map((a) => ({
                kind: a.kind,
                message: a.message,
                ...(a.field ? { field: a.field } : {}),
                shown: a.shown,
            })),
            warnings: result.warnings,
            droppedSettings: result.droppedSettings,
            model: modelOut,
            prompt: promptOut,
        };
        return jsonResponse(response);
    } catch (error) {
        if (error instanceof AliasUnavailableError && error.message.includes('is not ready')) {
            // The pairing is knowable: the alias exists and names its missing model.
            const response: FitResponse = {
                verdict: 'cannot_run',
                reason: error.message,
                adaptations: [],
                warnings: [],
                droppedSettings: [],
                model: {
                    providerId: '',
                    providerModelId: '',
                    ...(typeof request.model === 'string'
                        ? { aliasId: request.model }
                        : 'aliasId' in request.model
                          ? { aliasId: request.model.aliasId }
                          : {}),
                },
                prompt: { promptId: request.prompt.promptRef?.promptId ?? 'inline', draft: Boolean(request.prompt.promptRef?.draft) },
            };
            return jsonResponse(response);
        }
        const outcome = toErrorOutcome(error);
        return errorResponse(outcome.httpStatus, outcome.code, outcome.message);
    }
};
