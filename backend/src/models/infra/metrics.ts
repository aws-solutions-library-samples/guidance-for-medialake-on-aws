/**
 * CloudWatch namespace for the Models workers' Powertools metrics.
 *
 * One namespace for every Models worker so their metrics (`StaleJobsFound`,
 * `AsyncJobWorkerFailures`, `ProviderJobsWoken`, …) are found and alarmed on in one
 * place instead of the platform-wide `MediaLake` namespace the Lambda env var sets.
 * The constructor option takes precedence over `POWERTOOLS_METRICS_NAMESPACE`.
 *
 * The shared `backgroundMiddleware` flushes the buffer after each invocation;
 * without that flush `addMetric` only buffers and nothing is emitted.
 */

export const MODELS_METRICS_NAMESPACE = 'MediaLake/Models';
