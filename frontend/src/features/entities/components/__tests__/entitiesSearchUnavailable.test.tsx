/**
 * The entities list's 503 SEARCH_UNAVAILABLE notice: an inline message with Retry,
 * shown only for that error.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { ApiError } from '@/shared/api';
import { isSearchUnavailable } from '../../api/lifecycle';
import { EntitiesSearchUnavailable } from '../EntitiesSearchUnavailable';

function apiError(code: string, status = 503) {
  return new ApiError({ status, error: { code, message: 'boom' } } as never);
}

describe('EntitiesSearchUnavailable', () => {
  it('says search is unavailable and retries on demand', async () => {
    const onRetry = vi.fn();
    render(<EntitiesSearchUnavailable error={apiError('SEARCH_UNAVAILABLE')} onRetry={onRetry} />);
    expect(screen.getByRole('alert')).toHaveTextContent('SEARCH_UNAVAILABLE');
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.RETRY' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('renders nothing for another API error', () => {
    const { container } = render(
      <EntitiesSearchUnavailable error={apiError('INTERNAL_ERROR', 500)} onRetry={vi.fn()} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing without an error or for a non-API error', () => {
    for (const error of [null, undefined, new Error('SEARCH_UNAVAILABLE')]) {
      const { container, unmount } = render(
        <EntitiesSearchUnavailable error={error} onRetry={vi.fn()} />
      );
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
    expect(isSearchUnavailable(new Error('SEARCH_UNAVAILABLE'))).toBe(false);
    expect(isSearchUnavailable(apiError('SEARCH_UNAVAILABLE'))).toBe(true);
  });
});
