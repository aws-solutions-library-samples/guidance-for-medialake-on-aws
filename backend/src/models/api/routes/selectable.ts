/**
 * GET /models/selectable?capability=<cap> — selectable invoke targets for pickers.
 *
 * Returns the capability-filtered union of:
 *   - named aliases (kind: 'alias')
 *   - onboarded provider models (kind: 'providerModel') — directly selectable
 *
 * Powers the pipeline/node model picker and the UI. Both forms resolve through
 * the Models Service, so a tenant with no aliases can still select a provider
 * model directly as soon as a provider is onboarded.
 */

import type { RouteHandler } from '../router.js';
import { jsonResponse, errorResponse } from '@medialake/utilities';
import { SelectableQuerySchema } from '../models.js';
import {
    getModelPolicy,
    listAliases,
    listAllProviderModels,
} from '../../infra/catalog-repository.js';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';
import { embeddingCapabilities } from '../../domain/bedrock-families.js';
import { syncModalitiesForCapabilities } from '../../domain/embed-routing.js';
import { isAllowedByPolicy } from '../../domain/policy-checker.js';

export const selectable: RouteHandler = async (event, ctx, _params) => {
    const parsed = SelectableQuerySchema.safeParse(event.queryStringParameters ?? {});
    if (!parsed.success) {
        const details = parsed.error.issues.map((i) => ({
            field: i.path.join('.'),
            message: i.message,
        }));
        return errorResponse(422, 'VALIDATION_ERROR', 'Invalid query parameters', undefined, details);
    }

    const { capability } = parsed.data;

    // The whole catalog, not one page: `capability` is derived from a model's
    // modalities rather than stored, so it cannot be pushed into the DynamoDB
    // query — filtering a truncated page would make every model past the cut
    // silently unselectable (observed: 3 of 10 speech-to-text models returned,
    // `fal-ai/wizper` missing, once 1,394 fal endpoints were synced).
    //
    // The policy rides along so the picker can say "not allowed" at AUTHOR time.
    // Enforcement stays where it is (every invoke path); this is the same decision
    // surfaced earlier, so a builder is not allowed to save a node whose model
    // will be refused the first time the pipeline runs.
    const [aliasPage, providerModels, policy] = await Promise.all([
        listAliases(ctx.tenantId, 200),
        listAllProviderModels(ctx.tenantId),
        getModelPolicy(ctx.tenantId),
    ]);

    const aliasItems = aliasPage.items
        .filter((a) => !capability || a.capability === capability)
        .map((a) => ({
            kind: 'alias' as const,
            aliasId: a.aliasId,
            displayName: a.displayName,
            capability: a.capability,
            routeCount: a.routes.length,
            enabled: a.enabled,
        }));

    const providerModelItems = providerModels
        .map((pm) => ({ pm, capabilities: deriveCapabilities(pm) }))
        .filter(({ capabilities }) => !capability || capabilities.includes(capability))
        .map(({ pm, capabilities }) => ({
            kind: 'providerModel' as const,
            providerId: pm.providerId,
            providerModelId: pm.providerModelId,
            displayName: pm.modelName,
            region: pm.region,
            status: pm.status,
            /**
             * Carried into the PICKER, not just the catalog grid, because this is
             * where the choice is actually made. A label that only appears on a
             * browse page a user may never open does not inform the decision it
             * exists to inform.
             */
            trainsOnInput: pm.trainsOnInput ?? false,
            /**
             * Whether the tenant policy would let an invocation of this model
             * through — the same `policyRefusal` decision the invoke path enforces,
             * asked here so the picker can disable the option instead of letting a
             * builder discover the refusal from a failed run.
             *
             * Not applied as a FILTER: a disallowed model stays in the list, greyed,
             * so the builder can see it exists and that policy — not a sync gap — is
             * what withholds it.
             */
            allowedByPolicy: isAllowedByPolicy(policy, pm),
            /**
             * Present when the catalog lists this model but this service cannot
             * invoke it (a WebSocket-only or speech-to-speech model). Kept in the
             * list and disabled, for the same reason a policy-blocked model is:
             * so a builder sees it exists and learns why it is unavailable.
             */
            ...(pm.unsupportedReason ? { unsupportedReason: pm.unsupportedReason } : {}),
            /**
             * True when the PROVIDER has not entitled this account to the model
             * (`access: request_access`). Disabled in the picker beside the two
             * flags above but kept apart from both, because each names a different
             * fix: a Media Lake gap, a tenant policy, or — here — a request in the
             * provider's own console followed by a re-sync.
             */
            ...(pm.access === 'request_access' ? { accessRequired: true } : {}),
            capabilities,
            /**
             * What this model can be ASKED for, so the picker's dependent controls
             * are driven by the catalog instead of hardcoded per node.
             *
             * `null` when the model has no family/scope/segmentation surface (a
             * single-embedding model like Cohere), which is what lets a UI hide
             * those controls rather than render three empty dropdowns.
             *
             * Carried on the picker response specifically because the model field
             * is where a UI learns which model was chosen — a separate lookup would
             * be a second round trip for a fact this response already knows, and
             * would have to be re-issued on every model change.
             */
            embeddingCapabilities: embeddingCapabilities(pm.providerModelId),
            /**
             * The modalities this model answers inline, for an embedding model only.
             * The node panel uses it as a guard: a step derived to run inline on a
             * model that cannot is refused in the panel, not at run time.
             */
            ...(capabilities.includes('embed')
                ? { syncModalities: [...syncModalitiesForCapabilities(capabilities)] }
                : {}),
        }));

    return jsonResponse({ items: [...aliasItems, ...providerModelItems] });
};
