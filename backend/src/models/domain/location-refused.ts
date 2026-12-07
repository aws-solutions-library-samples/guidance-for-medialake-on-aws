/**
 * `MODEL_LOCATION_REFUSED` and `DATA_RESIDENCY_REFUSED`.
 *
 * Raised when a runtime model has Deployments that could take the call, but every one of them
 * is excluded: by the tenant's `allowedLocations` / `allowedJurisdictions`, or because it sits
 * in a jurisdiction the input data may not be moved to. Neither clears by itself, so neither
 * is retryable, and nothing is transferred when either is raised.
 *
 * Pure: no AWS imports. `application/error-outcome.ts` classifies them by `name`.
 */

export const MODEL_LOCATION_REFUSED = 'MODEL_LOCATION_REFUSED';
export const DATA_RESIDENCY_REFUSED = 'DATA_RESIDENCY_REFUSED';

export interface LocationRefusalDetails {
    providerModelId?: string;
    installationId?: string;
    /** The locations the candidates were in, and why each was refused. */
    refused: { locationId: string; reason: string }[];
}

export class ModelLocationRefusedError extends Error {
    readonly code = MODEL_LOCATION_REFUSED;
    readonly statusCode = 403;
    readonly retryable = false;
    readonly details: LocationRefusalDetails;

    constructor(message: string, details: LocationRefusalDetails) {
        super(message);
        this.name = 'ModelLocationRefusedError';
        this.details = details;
    }
}

export class DataResidencyRefusedError extends Error {
    readonly code = DATA_RESIDENCY_REFUSED;
    readonly statusCode = 403;
    readonly retryable = false;
    readonly details: LocationRefusalDetails;

    constructor(message: string, details: LocationRefusalDetails) {
        super(message);
        this.name = 'DataResidencyRefusedError';
        this.details = details;
    }
}
