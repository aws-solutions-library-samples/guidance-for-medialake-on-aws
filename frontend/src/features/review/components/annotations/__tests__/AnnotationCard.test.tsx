/**
 * AnnotationCard auto-save tests.
 *
 * Body edits are committed on a ~800ms debounce (one PUT after the value
 * settles, not per keystroke); a failed write surfaces a retry affordance and
 * keeps the local edit. The OPEN↔RESOLVED toggle is an immediate PUT.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { createElement, type ReactNode } from 'react';
import { render, screen, waitFor, act } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('@/shared/api/apiClient', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));

import { api } from '@/shared/api/apiClient';
import { AnnotationCard } from '../AnnotationCard';
import type { Annotation } from '../../../types/review';

let queryClient: QueryClient;
function wrapper({ children }: { children: ReactNode }) {
  return createElement(QueryClientProvider, { client: queryClient }, children);
}

const annotation: Annotation = {
  annotationId: 'ann-1',
  reviewId: 'rev-1',
  tenantId: 't-1',
  commentType: 'REGION',
  author: { id: 'me' },
  body: 'Original',
  status: 'OPEN',
  revisionCycle: 0,
  extent: { kind: 'region', box: { x: 0.1, y: 0.1, width: 0.2, height: 0.2 } },
};

beforeEach(() => {
  vi.clearAllMocks();
  queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
});

afterEach(() => {
  vi.useRealTimers();
});

function renderCard(overrides: Partial<Annotation> = {}) {
  return render(
    <AnnotationCard
      reviewId="rev-1"
      annotation={{ ...annotation, ...overrides }}
      revisionCycle={0}
      currentUserId="me"
      participants={['me', 'other']}
    />,
    { wrapper }
  );
}

describe('AnnotationCard auto-save', () => {
  it('debounces body edits into a single PUT after the value settles', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    vi.mocked(api.put).mockResolvedValue({ data: { ...annotation, body: 'Original edited' } });

    renderCard();
    const textarea = screen.getByLabelText('Note text');
    await user.type(textarea, ' edited');

    // No PUT before the debounce window elapses.
    expect(api.put).not.toHaveBeenCalled();

    await act(async () => {
      vi.advanceTimersByTime(900);
    });

    await waitFor(() => expect(api.put).toHaveBeenCalledTimes(1));
    expect(api.put).toHaveBeenCalledWith(
      'reviews/rev-1/annotations/ann-1',
      expect.objectContaining({ body: expect.stringContaining('edited') })
    );
  });

  it('surfaces a retry affordance when the write fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    vi.mocked(api.put).mockRejectedValue(new Error('network'));

    renderCard();
    await user.type(screen.getByLabelText('Note text'), '!');
    await act(async () => {
      vi.advanceTimersByTime(900);
    });

    await waitFor(() => expect(screen.getByText(/changes kept locally/i)).toBeInTheDocument());
    expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument();
  });

  it('toggles OPEN→RESOLVED with an immediate PUT', async () => {
    vi.mocked(api.put).mockResolvedValue({ data: { ...annotation, status: 'RESOLVED' } });
    renderCard();
    await userEvent.click(screen.getByRole('button', { name: /Resolve/i }));
    await waitFor(() => expect(api.put).toHaveBeenCalled());
    expect(api.put).toHaveBeenCalledWith(
      'reviews/rev-1/annotations/ann-1',
      expect.objectContaining({ status: 'RESOLVED' })
    );
  });
});
