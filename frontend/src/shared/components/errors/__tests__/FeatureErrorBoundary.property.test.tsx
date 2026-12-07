/**
 * FeatureErrorBoundary Property Tests
 *
 * Property-based tests using fast-check to verify that the retry action
 * invokes the onReset callback for any error.
 *
 * FeatureErrorBoundary retry invokes onReset callback
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import type { ReactNode } from 'react';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';

// Mock logger to avoid noise
vi.mock('@/utils/logger', () => ({
  logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));

// Mock framer-motion to avoid animation issues in tests
vi.mock('framer-motion', () => ({
  motion: {
    div: (props: { children?: ReactNode; [key: string]: unknown }) => {
      const { children, initial, animate, transition, ...rest } = props;
      void initial;
      void animate;
      void transition;
      return <div {...rest}>{children}</div>;
    },
  },
}));

import { FeatureErrorBoundary } from '../FeatureErrorBoundary';

/**
 * A component that throws an error on render to trigger the error boundary.
 */
function ThrowingComponent({ error }: { error: Error }): never {
  throw error;
}

describe('FeatureErrorBoundary Property Tests', () => {
  afterEach(() => {
    cleanup();
  });

  /**
   * FeatureErrorBoundary retry invokes onReset callback
   *
   * For any error caught by a FeatureErrorBoundary that has an onReset prop,
   * when the user triggers the retry action, the onReset callback should be
   * invoked exactly once before the error state is cleared.
   */
  it('should invoke onReset exactly once when retry is clicked for any error', () => {
    // Suppress React error boundary console.error noise
    const consoleSpy = vi.spyOn(console, 'error').mockImplementation(() => {});

    fc.assert(
      fc.property(
        fc.string({ minLength: 1, maxLength: 200 }).filter((s) => s.trim().length > 0),
        (errorMessage) => {
          cleanup();

          const error = new Error(errorMessage);
          const onReset = vi.fn();

          render(
            <FeatureErrorBoundary feature="TestFeature" onReset={onReset}>
              <ThrowingComponent error={error} />
            </FeatureErrorBoundary>
          );

          // The error boundary should have caught the error and rendered the retry button
          const retryButton = screen.getByRole('button');
          expect(retryButton).toBeInTheDocument();

          // onReset should not have been called yet
          expect(onReset).not.toHaveBeenCalled();

          // Click retry
          fireEvent.click(retryButton);

          // onReset should have been called exactly once
          expect(onReset).toHaveBeenCalledTimes(1);
        }
      ),
      { numRuns: 100 }
    );

    consoleSpy.mockRestore();
  });
});
