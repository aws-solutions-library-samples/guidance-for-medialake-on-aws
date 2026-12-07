/**
 * DefaultErrorComponent Property Tests
 *
 * Property-based tests using fast-check to verify the error component
 * renders correctly for any arbitrary error.
 *
 * Error component renders error message and retry action for any error
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import * as fc from 'fast-check';
import { render, screen, cleanup } from '@testing-library/react';

// Mock @tanstack/react-router before importing the component
vi.mock('@tanstack/react-router', () => ({
  useRouter: () => ({ invalidate: vi.fn() }),
}));

// Mock logger to avoid noise
vi.mock('@/utils/logger', () => ({
  logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn(), debug: vi.fn() },
}));

import { DefaultErrorComponent } from '../DefaultErrorComponent';

describe('DefaultErrorComponent Property Tests', () => {
  afterEach(() => {
    cleanup();
  });

  /**
   * Error component renders error message and retry action for any error
   *
   * For any Error object with an arbitrary message string, rendering the
   * DefaultErrorComponent should produce output containing the error's message
   * text and a clickable retry element.
   */
  it('should render error message and retry button for any error', () => {
    fc.assert(
      fc.property(
        fc.string({ minLength: 1, maxLength: 200 }).filter((s) => s.trim().length > 0),
        (errorMessage) => {
          cleanup();

          const error = new Error(errorMessage);
          const reset = vi.fn();

          const { container } = render(<DefaultErrorComponent error={error} reset={reset} />);

          // Error message should be rendered in the paragraph
          const paragraph = container.querySelector('p');
          expect(paragraph).not.toBeNull();
          expect(paragraph!.textContent).toBe(errorMessage);

          // Retry button should be present
          const retryButton = screen.getByRole('button');
          expect(retryButton).toBeInTheDocument();
        }
      ),
      { numRuns: 100 }
    );
  });
});
