/**
 * POST /models/estimate — the expected cost of a request before it runs (prompts
 * v3 design §9 item 9).
 *
 * Body: `{ model: ModelReference, prompt?: PromptRef, usage?: UsageQuantities }`.
 * The quantities come from the caller where it knows them (seconds of video or
 * audio, images, expected output tokens); from the prompt's compile estimate for
 * input tokens when a prompt is given and the caller did not say; and the
 * segmentation pass count multiplies token quantities. Priced with the same
 * `calculateCost` the invocation records use, from the model's catalog rates, so
 * the estimate and the bill come from one table. Nothing is invoked or recorded.
 *
 * Answer: `{ cost: CostResult, usage, passCount, model }`. A model with no rate
 * answers `cost.totalCost: null` with the reason, never a confident zero.
 */

import { errorResponse, jsonResponse } from '@medialake/utilities';
import { z } from 'zod';
import { toErrorOutcome } from '../../application/error-outcome.js';
import { coerceModelReference, resolveModelReference } from '../../domain/catalog-resolver.js';
import { calculateCost } from '../../domain/cost-calculator.js';
import type { UsageQuantities, UsageUnit } from '../../domain/models.js';
import { resolvePrompt } from '../../infra/prompt-resolver.js';
import { ModelReferenceSchema, PromptRefSchema } from '../models.js';
import type { RouteHandler } from '../router.js';
import { onBehalfOfFrom } from './invoke.js';

const nonNegative = z.number().min(0).optional();

export const EstimateRequestSchema = z.object({
    model: ModelReferenceSchema,
    prompt: PromptRefSchema.optional(),
    usage: z
        .object({
            inputTokens: nonNegative,
            outputTokens: nonNegative,
            images: nonNegative,
            audioSeconds: nonNegative,
            videoSeconds: nonNegative,
            characters: nonNegative,
            outputs: nonNegative,
        })
        .strict()
        .default({}),
});
export type EstimateRequest = z.infer<typeof EstimateRequestSchema>;

/** The units a caller asked to be priced: every quantity it gave, scaled by the passes. */
export function expectedUsage(
    usage: UsageQuantities,
    passCount: number,
): { usage: UsageQuantities; expected: UsageUnit[] } {
    const passes = Math.max(1, passCount);
    const scaled: UsageQuantities = { ...usage };
    for (const key of ['inputTokens', 'outputTokens'] as const) {
        if (typeof scaled[key] === 'number') scaled[key] = scaled[key]! * passes;
    }
    const expected = (Object.keys(scaled) as UsageUnit[]).filter(
        (key) => typeof scaled[key] === 'number' && scaled[key]! > 0,
    );
    return { usage: scaled, expected };
}

export const estimate: RouteHandler = async (event, ctx, _params) => {
    const body = event.body ? JSON.parse(event.body) : {};
    const parsed = EstimateRequestSchema.safeParse(body);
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
            request.prompt ? resolvePrompt(request.prompt, domainCtx) : Promise.resolve(null),
            resolveModelReference(coerceModelReference(request.model), domainCtx),
        ]);
        const given: UsageQuantities = { ...request.usage };
        if (compiled && given.inputTokens === undefined && compiled.estimatedTokens > 0) {
            given.inputTokens = compiled.estimatedTokens;
        }
        const passCount = compiled?.needs.passCount || 1;
        const { usage, expected } = expectedUsage(given, passCount);
        const cost = calculateCost(model, usage, { expected });
        return jsonResponse({
            cost,
            usage,
            passCount,
            model: {
                providerId: model.providerId,
                providerModelId: model.providerModelId,
                ...(model.source?.kind === 'alias' ? { aliasId: model.source.aliasId } : {}),
            },
            ...(compiled
                ? { prompt: { promptId: compiled.promptId, version: compiled.version ? String(compiled.version) : undefined } }
                : {}),
        });
    } catch (error) {
        const outcome = toErrorOutcome(error);
        return errorResponse(outcome.httpStatus, outcome.code, outcome.message);
    }
};
