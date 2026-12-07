/**
 * GET /models/usage/models/{modelId} — per-model usage from invocation records.
 *
 * Filters invocation records by modelId and returns aggregated usage.
 *
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { sumUsage } from '../../domain/cost-units.js';
import type { UsageQuantities } from '../../domain/models.js';
import { listRecentInvocations } from '../../infra/invocation-repository.js';

export const getModelUsage: RouteHandler = async (_event, ctx, params) => {
    const modelId = params.modelId;

    if (!modelId) {
        return errorResponse(400, 'VALIDATION_ERROR', 'modelId parameter is required');
    }

    const records = await listRecentInvocations(ctx.tenantId, 1000);

    // Filter by modelId
    const modelRecords = records.filter((r) => r.logicalModelId === modelId);

    let totalUsage: UsageQuantities = {};
    let totalCost = 0;
    let hasPricing = false;

    const byInvocationType: Record<string, {
        type: string;
        count: number;
        usage: UsageQuantities;
    }> = {};

    for (const record of modelRecords) {
        totalUsage = sumUsage([totalUsage, record.usage ?? {}]);

        if (record.cost.totalCost !== null) {
            totalCost += record.cost.totalCost;
            hasPricing = true;
        }

        const type = record.invocationType;
        if (!byInvocationType[type]) {
            byInvocationType[type] = {
                type,
                count: 0,
                usage: {},
            };
        }

        byInvocationType[type].count++;
        byInvocationType[type].usage = sumUsage([byInvocationType[type].usage, record.usage ?? {}]);
    }

    const response = {
        modelId,
        summary: {
            invocationCount: modelRecords.length,
            usage: totalUsage,
            totalCost: hasPricing ? totalCost : null,
            currency: 'USD',
        },
        byInvocationType: Object.values(byInvocationType),
    };

    return jsonResponse(response);
};
