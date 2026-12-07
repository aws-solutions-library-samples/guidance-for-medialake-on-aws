/**
 * The routing decision a job is pinned to.
 *
 * Written to the job item (`JobRecord.routing`) with a conditional write BEFORE the
 * provider call, and carried on the provider handle the job persists, so recovery
 * (`check`/`fetch`) always uses the same Deployment. Pure types, no AWS.
 */

/** The outcome of submitting to the pinned Deployment. */
export type Acceptance = 'accepted' | 'ambiguous' | 'not_accepted';

export interface JobRouting {
    deploymentId: string;
    locationId: string;
    driverId: string;
    driverVersion: string;
    routingDecisionId: string;
    installationId: string;
    /** 0 for the job's first decision; +1 for each decision after a `not_accepted`. */
    attempt: number;
    /** `pending` from the pin until the submit's outcome is recorded. */
    acceptance: 'pending' | Acceptance;
    decidedAt: string;
    /**
     * The residency decision this route passed: the input's location and the
     * chosen one. The transfer broker copies an input only when it is recorded and `allowed`.
     */
    residency?: ResidencyDecision;
}

export interface ResidencyDecision {
    decision: 'allowed';
    inputLocationId: string;
    targetLocationId: string;
}

/** The part of {@link JobRouting} the provider handle carries. */
export type HandleRouting = Pick<
    JobRouting,
    'deploymentId' | 'locationId' | 'driverId' | 'driverVersion' | 'routingDecisionId'
>;
