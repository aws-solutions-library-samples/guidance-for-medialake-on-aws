/**
 * LearnMoreLink — leaves the reader's work where it is.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

import { LearnMoreLink } from '../components/LearnMoreLink';

describe('LearnMoreLink', () => {
  it('points at the chapter and opens it in a new tab without an opener', () => {
    render(<LearnMoreLink chapter="08-deploying" />);
    const link = screen.getByRole('link', { name: 'LEARN_MORE_ARIA' });
    expect(link).toHaveAttribute('href', '/help/08-deploying');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });
});
