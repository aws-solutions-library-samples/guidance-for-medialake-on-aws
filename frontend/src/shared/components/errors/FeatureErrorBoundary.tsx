/**
 * Feature-Specific Error Boundary
 *
 * Provides granular error boundaries for feature modules with feature name context.
 */

import { Component, ErrorInfo, ReactNode } from 'react';
import { motion } from 'framer-motion';
import { clsx } from 'clsx';
import { logger } from '@/utils/logger';
import i18n from '@/i18n/i18n';
import type { ErrorLogContext } from './ErrorBoundary';

interface FeatureErrorBoundaryProps {
  feature: string;
  children: ReactNode;
  fallback?: ReactNode;
  onError?: (error: Error, errorInfo: ErrorInfo) => void;
  onReset?: () => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export interface FeatureErrorLogContext extends ErrorLogContext {
  feature: string;
  [key: string]: unknown;
}

export class FeatureErrorBoundary extends Component<FeatureErrorBoundaryProps, State> {
  public state: State = {
    hasError: false,
    error: null,
  };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    const context: FeatureErrorLogContext = {
      feature: this.props.feature,
      errorName: error.name,
      errorMessage: error.message,
      componentStack: errorInfo.componentStack || '',
      url: typeof window !== 'undefined' ? window.location.href : '',
      userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : '',
      timestamp: new Date().toISOString(),
    };

    // Log error with feature context
    logger.error(`Feature error: ${this.props.feature}`, context);

    // Call optional error handler
    this.props.onError?.(error, errorInfo);
  }

  private handleRetry = () => {
    this.props.onReset?.();
    this.setState({ hasError: false, error: null });
  };

  public render() {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback;
      }

      return (
        <motion.div
          initial={{ opacity: 0, scale: 0.95 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.3 }}
          className="flex items-center justify-center p-6"
        >
          <div
            className={clsx(
              'max-w-sm w-full p-6 rounded-xl surface-backdrop surface-noise border',
              'bg-[var(--surface-bg)] border-[var(--surface-border)]'
            )}
          >
            <h2 className={clsx('text-lg font-semibold mb-2', 'text-text')}>
              {i18n.t('ERRORS.FEATURE_ERROR', { feature: this.props.feature })}
            </h2>
            <p className={clsx('text-sm mb-4', 'text-text-secondary')}>
              {this.state.error?.message || i18n.t('ERRORS.GENERIC')}
            </p>
            <button
              onClick={this.handleRetry}
              className={clsx(
                'w-full px-3 py-2 rounded-lg text-sm font-medium transition-all duration-200',
                // Raised tier — opaque object on the glass card (no nested blur).
                'border',
                'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)] text-[var(--color-text)]',
                'shadow-[var(--surface-raised-shadow)] hover:shadow-[var(--surface-raised-shadow-hover)]'
              )}
            >
              {i18n.t('ACTIONS.TRY_AGAIN')}
            </button>
          </div>
        </motion.div>
      );
    }

    return this.props.children;
  }
}

/**
 * Default fallback component for feature errors
 */
export function FeatureErrorFallback({ feature }: { feature: string }) {
  return (
    <div
      className={clsx(
        'p-4 rounded-lg border',
        'bg-status-error-bg border-status-error-border text-status-error-text'
      )}
    >
      <p className="text-sm">{i18n.t('ERRORS.UNABLE_TO_LOAD', { feature })}</p>
    </div>
  );
}
