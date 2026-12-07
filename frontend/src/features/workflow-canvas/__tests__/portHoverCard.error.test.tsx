import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PortHoverCard } from '../components/PortHoverCard';

describe('PortHoverCard — failure ports', () => {
  it('says what a failure path carries, rather than that its fields are undeclared', () => {
    render(
      <PortHoverCard
        direction="output"
        port={{ name: 'failure', label: 'Failure', kinds: ['error'] } as never}
      />
    );
    expect(screen.getByText(/read the node's error/i)).toBeInTheDocument();
    expect(screen.queryByText(/not declared its fields/i)).not.toBeInTheDocument();
  });

  it('still says "not declared" for an ordinary output with no fields', () => {
    render(
      <PortHoverCard
        direction="output"
        port={{ name: 'out', label: 'Out', kinds: ['data'] } as never}
      />
    );
    expect(screen.getByText(/not declared its fields/i)).toBeInTheDocument();
  });
});
