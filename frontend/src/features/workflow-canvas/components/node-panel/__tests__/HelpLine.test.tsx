/** HelpLine shows More only when the line is cut or a longer description waits behind it. */
import { render, screen } from '@/test/utils';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { HelpLine } from '../HelpLine';

describe('HelpLine', () => {
  it('shows a whole description that fits with no More', () => {
    render(<HelpLine text="Width of the thumbnail." moreLabel="More" lessLabel="Less" />);
    expect(screen.getByText('Width of the thumbnail.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'More' })).not.toBeInTheDocument();
  });

  it('offers the longer description behind a short help', async () => {
    render(
      <HelpLine
        text="The text to embed."
        fullText="The text to embed. Up to 50,000 characters."
        moreLabel="More"
        lessLabel="Less"
      />
    );
    await userEvent.click(screen.getByRole('button', { name: 'More' }));
    expect(screen.getByText(/Up to 50,000 characters/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Less' })).toHaveAttribute('aria-expanded', 'true');
  });
});
