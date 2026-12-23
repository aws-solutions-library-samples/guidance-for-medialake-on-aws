/**
 * Batch inference processor for async jobs.
 *
 * Processes up to 100 inputs sequentially, invoking the provider
 * for each input and collecting results.
 *
 */

import { Logger } from '@aws-lambda-powertools/logger';
import { generateText } from 'ai';
import { providerTokenCounts } from '../../infra/ai-usage.js';
import { safeAiSdkDownload } from '../../infra/ai-sdk-download.js';
import { toAiSdkModel } from '../../infra/provider-adapters.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';
import type { UsageQuantities } from '../../domain/models.js';
import { resolveModelReference } from '../../domain/catalog-resolver.js';

const logger = new Logger({ serviceName: 'batch-processor' });

export interface BatchProcessingResult {
    result: Record<string, unknown>;
    /**
     * Token totals across every input in the batch.
     *
     * Replaces a `cost` computed in this module, which was always null by
     * construction: the synthetic `ResolvedModel` below carries `metadata: {}`, so
     * `calculateCost` had no rate to apply and every batch job was recorded
     * unpriced no matter what the catalog held. Summing the tokens and letting the
     * worker price them once is the same arithmetic against a rate that exists.
     */
    usage: UsageQuantities;
}

interface BatchInput {
    messages?: { role: string; content: string }[];
    [key: string]: unknown;
}

/**
 * Process a batch inference job.
 *
 * Iterates over up to 100 inputs, invoking the model for each.
 * Accumulates results and total cost across all invocations.
 */
export async function processBatchInference(payload: HydratedJobPayload): Promise<BatchProcessingResult> {
    logger.info('Starting batch inference', {
        jobId: payload.jobId,
        modelId: payload.logicalModelId,
        provider: payload.provider,
    });

    const requestPayload = payload.requestPayload as {
        inputs: BatchInput[];
        config?: { temperature?: number; maxTokens?: number };
        prompt?: unknown;
    };

    const inputs = requestPayload.inputs ?? [];
    if (inputs.length > 100) {
        throw new Error('Batch size exceeds maximum of 100 inputs');
    }

    // Resolve the model from the catalog.
    //
    // This used to be a hand-built `ResolvedModel` literal with
    // `capabilities: ['chat']`, `status: 'active'` and empty `metadata` hardcoded.
    // That bypassed catalog truth in three ways that all matter: a deprecated or
    // withdrawn model was invoked as though it were active; `metadata.pricing` was
    // absent so `calculateCost` could not price a single input and every batch
    // reported a cost it had not actually established; and `credentials` were
    // absent, so any provider that authenticates with a key rather than IAM failed
    // inside the SDK. Resolving gets all three right by construction.
    const resolvedModel = await resolveModelReference(
        {
            providerId: payload.provider as never,
            providerModelId: payload.providerModelId,
            region: payload.region,
        },
        {
            tenantId: payload.tenantId,
            userId: payload.userId,
            correlationId: payload.jobId,
        },
    );

    const aiModel = toAiSdkModel(resolvedModel, resolvedModel.credentials);
    const config = requestPayload.config ?? {};

    const results: Record<string, unknown>[] = [];
    let totalInputTokens = 0;
    let totalOutputTokens = 0;
    let failedCount = 0;

    for (let i = 0; i < inputs.length; i++) {
        const input = inputs[i];

        try {
            const messages = (input.messages ?? [{ role: 'user', content: JSON.stringify(input) }]).map(
                (m: { role: string; content: string }) => ({
                    role: m.role as 'system' | 'user' | 'assistant',
                    content: m.content,
                }),
            );

            const result = await generateText({
                model: aiModel,
                messages,
                // A batch item's messages are the caller's own, system role included,
                // exactly as before AI SDK 7.
                allowSystemInMessages: true,
                temperature: config.temperature,
                maxOutputTokens: config.maxTokens,
                // Batch messages are caller JSON and may carry media parts by URL.
                experimental_download: safeAiSdkDownload,
            });

            const counts = providerTokenCounts(result.usage);
            const usage = {
                inputTokens: counts.promptTokens ?? 0,
                outputTokens: counts.completionTokens ?? 0,
            };

            totalInputTokens += usage.inputTokens;
            totalOutputTokens += usage.outputTokens;

            results.push({
                index: i,
                status: 'succeeded',
                output: result.text,
                usage,
            });
        } catch (error) {
            const errMsg = error instanceof Error ? error.message : String(error);
            logger.warn('Batch input failed', { jobId: payload.jobId, index: i, error: errMsg });

            results.push({
                index: i,
                status: 'failed',
                error: errMsg,
            });
            failedCount++;
        }
    }

    logger.info('Batch inference completed', {
        jobId: payload.jobId,
        totalInputs: inputs.length,
        succeeded: inputs.length - failedCount,
        failed: failedCount,
    });

    return {
        result: {
            outputs: results,
            summary: {
                totalInputs: inputs.length,
                succeeded: inputs.length - failedCount,
                failed: failedCount,
                totalUsage: {
                    inputTokens: totalInputTokens,
                    outputTokens: totalOutputTokens,
                },
            },
        },
        usage: {
            inputTokens: totalInputTokens,
            outputTokens: totalOutputTokens,
        },
    };
}
