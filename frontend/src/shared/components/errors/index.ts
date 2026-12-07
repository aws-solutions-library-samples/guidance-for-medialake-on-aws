/**
 * Error Handling Components - Barrel Export
 *
 * Re-exports error boundary components for convenient importing.
 */

export { ErrorBoundary } from './ErrorBoundary';
export type { ErrorLogContext } from './ErrorBoundary';
export { FeatureErrorBoundary, FeatureErrorFallback } from './FeatureErrorBoundary';
export type { FeatureErrorLogContext } from './FeatureErrorBoundary';
export { DefaultErrorComponent } from './DefaultErrorComponent';
export { DefaultNotFoundComponent } from './DefaultNotFoundComponent';
