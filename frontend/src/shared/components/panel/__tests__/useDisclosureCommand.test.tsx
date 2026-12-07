/**
 * Collapse-all must not leave the card headers dead.
 *
 * The bug this replaces: cards resolved disclosure as `forcedOpen ?? localOpen`,
 * so once "collapse all" set `forcedOpen = false` the prop won forever — the
 * header click flipped local state with no visible effect and `aria-expanded`
 * reported the wrong value. The segment-metadata rail worked around it locally;
 * the metadata cards still had it. These pin the semantics for all of them.
 */

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useDisclosureCommand, useDisclosureCommander } from '../useDisclosureCommand';

/** A section with two cards, wired exactly as the real tabs wire them. */
function Section({ defaultOpen = true }: { defaultOpen?: boolean }) {
  const { command, collapseAll, expandAll } = useDisclosureCommander();
  return (
    <div>
      <button type="button" onClick={collapseAll}>
        collapse all
      </button>
      <button type="button" onClick={expandAll}>
        expand all
      </button>
      <Card name="one" command={command} defaultOpen={defaultOpen} />
      <Card name="two" command={command} defaultOpen={defaultOpen} />
    </div>
  );
}

function Card({
  name,
  command,
  defaultOpen,
}: {
  name: string;
  command: ReturnType<typeof useDisclosureCommander>['command'];
  defaultOpen: boolean;
}) {
  const { isOpen, toggle } = useDisclosureCommand(command, defaultOpen);
  return (
    <section>
      <button type="button" onClick={toggle} aria-expanded={isOpen} data-testid={`header-${name}`}>
        {name}
      </button>
      {isOpen && <p data-testid={`body-${name}`}>body {name}</p>}
    </section>
  );
}

const bodies = () => ({
  one: screen.queryByTestId('body-one'),
  two: screen.queryByTestId('body-two'),
});

describe('useDisclosureCommand', () => {
  it('starts at the default and needs no command to work', () => {
    render(<Section />);

    expect(bodies().one).not.toBeNull();
    expect(screen.getByTestId('header-one')).toHaveAttribute('aria-expanded', 'true');
  });

  it('collapses and expands every card in the section', async () => {
    render(<Section />);

    await userEvent.click(screen.getByRole('button', { name: 'collapse all' }));
    expect(bodies().one).toBeNull();
    expect(bodies().two).toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'expand all' }));
    expect(bodies().one).not.toBeNull();
    expect(bodies().two).not.toBeNull();
  });

  it('leaves a card header live after collapse all — the regression', async () => {
    render(<Section />);
    await userEvent.click(screen.getByRole('button', { name: 'collapse all' }));

    await userEvent.click(screen.getByTestId('header-one'));

    expect(bodies().one).not.toBeNull();
    expect(screen.getByTestId('header-one')).toHaveAttribute('aria-expanded', 'true');
    // Only the card the reader touched reopens.
    expect(bodies().two).toBeNull();
  });

  it('re-applies the same command to cards reopened in between', async () => {
    // A plain boolean prop cannot express this: the second press would not
    // change it, so nothing would happen.
    render(<Section />);
    await userEvent.click(screen.getByRole('button', { name: 'collapse all' }));
    await userEvent.click(screen.getByTestId('header-one'));
    expect(bodies().one).not.toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'collapse all' }));

    expect(bodies().one).toBeNull();
    expect(bodies().two).toBeNull();
  });

  it('keeps per-card state independent between commands', async () => {
    render(<Section defaultOpen={false} />);

    await userEvent.click(screen.getByTestId('header-two'));
    expect(bodies().one).toBeNull();
    expect(bodies().two).not.toBeNull();

    await userEvent.click(screen.getByRole('button', { name: 'expand all' }));
    expect(bodies().one).not.toBeNull();
    expect(bodies().two).not.toBeNull();
  });
});
