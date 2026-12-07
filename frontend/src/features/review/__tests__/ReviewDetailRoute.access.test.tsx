/**
 * ReviewDetailRoute — a review the caller may not open says so, instead of "not found".
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('../components/workspace', () => ({ WorkspaceShell: () => null }));
const detail = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('../hooks/useReviewDetail', () => ({ useReviewDetail: () => detail.current }));

import { ReviewDetailRoute } from '../ReviewDetailRoute';

describe('ReviewDetailRoute — access errors', () => {
  it('a 403 says the user has no access', () => {
    detail.current = { isLoading: false, isError: true, error: { status: 403 } };
    render(<ReviewDetailRoute reviewId="r-1" />);
    expect(
      screen.getByRole('heading', { name: /don’t have access to this review/ })
    ).toBeInTheDocument();
  });

  it('a 404 still says not found', () => {
    detail.current = { isLoading: false, isError: true, error: { status: 404 } };
    render(<ReviewDetailRoute reviewId="r-1" />);
    expect(screen.getByRole('heading', { name: 'Review not found' })).toBeInTheDocument();
  });
});
