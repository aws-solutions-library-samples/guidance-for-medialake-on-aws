/**
 * Enhanced Error Boundary with Structured Logging
 *
 * Catches React errors and logs them with rich context for debugging.
 */

import { Component, ErrorInfo, ReactNode } from 'react';
import { motion } from 'framer-motion';
import { clsx } from 'clsx';
import { logger } from '@/utils/logger';
import i18n from '@/i18n/i18n';

interface Props {
  children: ReactNode;
  fallback?: ReactNode;
  onError?: (error: Error, errorInfo: ErrorInfo) => void;
}

interface State {
  hasError: boolean;
  error: Error | null;
}

export interface ErrorLogContext {
  errorName: string;
  errorMessage: string;
  componentStack: string;
  url: string;
  userAgent: string;
  timestamp: string;
  [key: string]: unknown;
}

export class ErrorBoundary extends Component<Props, State> {
  public state: State = {
    hasError: false,
    error: null,
  };

  public static getDerivedStateFromError(error: Error): State {
    return { hasError: true, error };
  }

  public componentDidCatch(error: Error, errorInfo: ErrorInfo) {
    const context: ErrorLogContext = {
      errorName: error.name,
      errorMessage: error.message,
      componentStack: errorInfo.componentStack || '',
      url: typeof window !== 'undefined' ? window.location.href : '',
      userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : '',
      timestamp: new Date().toISOString(),
    };

    // Log error with structured context
    logger.error('React Error Boundary Caught', context);

    // Call optional error handler
    this.props.onError?.(error, errorInfo);
  }

  public render() {
    if (this.state.hasError) {
      if (this.props.fallback) {
        return this.props.fallback;
      }

      return (
        <motion.div
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.6 }}
          className="flex items-center justify-center min-h-screen p-8"
        >
          <div
            className={clsx(
              'max-w-md w-full p-8 rounded-2xl surface-backdrop surface-noise border shadow-lg',
              'bg-[var(--surface-bg)] border-[var(--surface-border)]'
            )}
          >
            <h1 className={clsx('text-2xl font-bold mb-4', 'text-text')}>
              {i18n.t('ERRORS.SOMETHING_WENT_WRONG')}
            </h1>
            <p className={clsx('text-sm mb-6', 'text-text-secondary')}>
              {this.state.error?.message || i18n.t('ERRORS.UNKNOWN')}
            </p>
            <button
              onClick={() => window.location.reload()}
              className={clsx(
                'w-full px-4 py-2 rounded-lg font-medium transition-all duration-200',
                // Raised tier — opaque object on the glass card. A second
                // surface-backdrop layer here produced muddy glass-on-glass.
                'border',
                'bg-[var(--surface-raised-bg)] border-[var(--surface-raised-border)] text-[var(--color-text)]',
                'shadow-[var(--surface-raised-shadow)] hover:shadow-[var(--surface-raised-shadow-hover)]'
              )}
            >
              {i18n.t('ACTIONS.RELOAD_PAGE')}
            </button>
          </div>
        </motion.div>
      );
    }

    return this.props.children;
  }
}
