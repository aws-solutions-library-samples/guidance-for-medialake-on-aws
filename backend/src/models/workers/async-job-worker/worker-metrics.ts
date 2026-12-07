/**
 * The async job worker's Powertools `Metrics` instance.
 *
 * In its own module so `run-job.ts` can record metrics on the same instance the
 * handler's `backgroundMiddleware` flushes; a second instance would buffer metrics
 * that are never written.
 */

import { Metrics } from '@aws-lambda-powertools/metrics';
import { MODELS_METRICS_NAMESPACE } from '../../infra/metrics.js';

export const workerMetrics = new Metrics({
    namespace: MODELS_METRICS_NAMESPACE,
    serviceName: 'async-job-worker',
});
