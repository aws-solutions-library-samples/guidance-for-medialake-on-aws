/**
 * `MODEL_UNAVAILABLE`: a runtime model with no Deployment that can take the call now.
 *
 * Raised for every way a self-hosted model can be unreachable BEFORE the call is
 * accepted: no eligible Deployment (none `ready` at `home` for the serving version), an
 * endpoint or function the platform says does not exist (SageMaker
 * `ValidationException` "Could not find endpoint" / `ResourceNotFound`, Lambda
 * `ResourceNotFoundException`), or an endpoint that is not `InService`. The message and
 * `details.blockingStatus` name the status that blocks it, so an operator sees
 * `waiting_for_capacity` or `Updating` rather than a generic 503.
 *
 * Retryable by default: every one of these clears by itself (the Deployment finishes
 * provisioning, the endpoint finishes updating) or by an operator action, and a later
 * submission can succeed. The location and residency refusals, which are NOT retryable,
 * are separate errors (`domain/location-refused.ts`).
 *
 * Pure: no AWS imports. `application/error-outcome.ts` classifies it by `name`.
 */

export const MODEL_UNAVAILABLE = 'MODEL_UNAVAILABLE';

/** What blocked the call, for the job record, the event and the operator. */
export interface ModelUnavailableDetails {
    providerModelId?: string;
    installationId?: string;
    deploymentId?: string;
    locationId?: string;
    /**
     * The status that blocks the call: a Deployment status (`waiting_for_capacity`,
     * `updating`, `failed`…), a Model aggregate status (`removed`), a platform status
     * (`Updating`, `endpoint_not_found`, `function_not_found`, `concurrency_throttled`) or
     * `not_installed`.
     */
    blockingStatus: string;
    statusReason?: string | null;
}

export class ModelUnavailableError extends Error {
    readonly code = MODEL_UNAVAILABLE;
    readonly statusCode = 503;
    readonly retryable: boolean;
    readonly details: ModelUnavailableDetails;

    constructor(message: string, details: ModelUnavailableDetails, opts: { retryable?: boolean } = {}) {
        super(message);
        this.name = 'ModelUnavailableError';
        this.details = details;
        this.retryable = opts.retryable ?? true;
    }
}

/** SageMaker statuses an endpoint passes through on its way to (or away from) `InService`. */
const NOT_IN_SERVICE =
    /\b(?:is not in service|not InService|OutOfService|Creating|Updating|SystemUpdating|RollingBack|Deleting|Failed|UpdateRollbackFailed)\b/;

/**
 * The platform's "this target does not exist / cannot serve" answers, as a blocking status.
 *
 * Returns null for anything else. Dispatches on the SDK error NAME first and reads the
 * message only to tell SageMaker's endpoint-specific `ValidationException` from every
 * other validation failure (a malformed request is not "unavailable"). Lambda's
 * `ResourceNotFoundException` is recognised by its function wording because DynamoDB and
 * others share the name.
 */
export function unavailableStatusOf(error: unknown): string | null {
    if (!(error instanceof Error)) return null;
    const message = error.message ?? '';
    switch (error.name) {
        case 'ResourceNotFound':
            return 'endpoint_not_found';
        case 'ValidationException':
            if (/could not find endpoint|endpoint .+ (?:of account .+ )?not found/i.test(message)) {
                return 'endpoint_not_found';
            }
            {
                const status = NOT_IN_SERVICE.exec(message);
                if (status && /endpoint/i.test(message)) return status[0];
            }
            return null;
        case 'ResourceNotFoundException':
            return /function not found|lambda/i.test(message) ? 'function_not_found' : null;
        default:
            return null;
    }
}
