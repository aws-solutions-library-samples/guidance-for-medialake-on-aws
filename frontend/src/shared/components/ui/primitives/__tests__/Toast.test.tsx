/**
 * Unit tests for the Toast primitive re-export.
 *
 * The implementation lives in @/shared/toast (React Aria ToastRegion). This
 * primitive module only re-exports Toaster + toast; assert the surface.
 */

import { describe, it, expect } from 'vitest';
import { render } from '@testing-library/react';
import { Toaster, toast } from '../Toast';

describe('Toaster', () => {
  it('renders without error', () => {
    const { container } = render(<Toaster />);
    // React Aria renders the region only when toasts are present; the component
    // mounts without throwing regardless.
    expect(container).toBeDefined();
  });

  it('accepts a custom className', () => {
    expect(() => render(<Toaster className="my-toaster" />)).not.toThrow();
  });
});

describe('toast', () => {
  it('is a callable function', () => {
    expect(typeof toast).toBe('function');
  });

  it('exposes the standardized severity + lifecycle methods', () => {
    for (const m of [
      'success',
      'error',
      'warning',
      'info',
      'loading',
      'promise',
      'dismiss',
      'update',
      'custom',
    ]) {
      expect(typeof (toast as unknown as Record<string, unknown>)[m]).toBe('function');
    }
  });
});
