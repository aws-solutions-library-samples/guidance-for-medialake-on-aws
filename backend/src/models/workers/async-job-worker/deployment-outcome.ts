/**
 * Per-Deployment invocation outcomes for rollout abort thresholds.
 *
 * A Rollout's `abort.maxErrorRatePct` stops a canary whose failure rate over `abort.window`
 * passes the threshold. The control plane reads it from CloudWatch: every job routed to a
 * runtime Deployment ends as one `RuntimeInvocations` data point, dimensioned by the
 * Deployment and the outcome, in `MediaLake/Models`.
 *
 * A job that was never routed (an external provider, a refusal before routing) records
 * nothing. Recording never fails the job: the metric is best effort, and a lost point only
 * makes the rate estimate smaller.
 */

import { Metrics, MetricUnit } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';
import type { JobRouting } from '../../domain/job-routing.js';

export const RUNTIME_INVOCATIONS_METRIC = 'RuntimeInvocations';
export type DeploymentOutcome = 'succeeded' | 'failed';

/** Its own instance: these dimensions must not leak onto the worker's other metrics. */
const outcomeMetrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'async-job-worker',
});

export interface OutcomePorts {
    readRouting(tenantId: string, jobId: string): Promise<JobRouting | null>;
    emit(deploymentId: string, locationId: string, outcome: DeploymentOutcome): void;
}

function emit(deploymentId: string, locationId: string, outcome: DeploymentOutcome): void {
    const single = outcomeMetrics.singleMetric();
    single.addDimension('DeploymentId', deploymentId);
    single.addDimension('Outcome', outcome);
    single.addMetadata('locationId', locationId);
    single.addMetric(RUNTIME_INVOCATIONS_METRIC, MetricUnit.Count, 1);
}

export async function recordDeploymentOutcome(
    tenantId: string,
    jobId: string,
    outcome: DeploymentOutcome,
    ports: Partial<OutcomePorts> = {},
): Promise<void> {
    const readRouting =
        ports.readRouting ??
        (async (t: string, j: string) => (await import('../../infra/invocation-repository.js')).getJobRouting(t, j));
    try {
        const routing = await readRouting(tenantId, jobId);
        // Only work the Deployment accepted counts against it; a not-accepted submit was
        // routed elsewhere or refused, and its error is not the Deployment's.
        if (!routing || routing.acceptance !== 'accepted') return;
        (ports.emit ?? emit)(routing.deploymentId, routing.locationId, outcome);
    } catch {
        // Best effort: never let the metric fail the job it describes.
    }
}
