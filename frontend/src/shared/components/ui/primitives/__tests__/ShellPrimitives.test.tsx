import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { SessionListRow } from '../SessionListRow';
import { TopBarSlot, TopBarSlotOutlet, TopBarSlotProvider } from '../TopBarSlot';

const HERE = dirname(fileURLToPath(import.meta.url));

describe('TopBarSlot', () => {
  it('renders its children inside the outlet, not where it is mounted', () => {
    render(
      <TopBarSlotProvider>
        <header data-testid="bar">
          <TopBarSlotOutlet aria-label="Space controls" />
        </header>
        <main data-testid="page">
          <TopBarSlot>
            <button type="button">Filter</button>
          </TopBarSlot>
        </main>
      </TopBarSlotProvider>
    );
    const button = screen.getByRole('button', { name: 'Filter' });
    expect(screen.getByTestId('bar')).toContainElement(button);
    expect(screen.getByTestId('page')).not.toContainElement(button);
    expect(screen.getByRole('group', { name: 'Space controls' })).toContainElement(button);
  });

  it('empties the outlet when the slot unmounts', async () => {
    function Toggle() {
      const [on, setOn] = useState(true);
      return (
        <>
          <button type="button" onClick={() => setOn(false)}>
            hide
          </button>
          {on && (
            <TopBarSlot>
              <span>in slot</span>
            </TopBarSlot>
          )}
        </>
      );
    }
    render(
      <TopBarSlotProvider>
        <TopBarSlotOutlet aria-label="slot" />
        <Toggle />
      </TopBarSlotProvider>
    );
    expect(screen.getByText('in slot')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'hide' }));
    expect(screen.queryByText('in slot')).toBeNull();
  });

  it('renders nothing without a provider', () => {
    const { container } = render(
      <TopBarSlot>
        <span>lost</span>
      </TopBarSlot>
    );
    expect(container).toBeEmptyDOMElement();
  });
});

describe('SessionListRow', () => {
  it('shows title and detail, marks the selected row, and reports a press', async () => {
    const onPress = vi.fn();
    render(
      <>
        <SessionListRow title="First" detail="2 min ago" selected onPress={onPress} />
        <SessionListRow title="Second" />
      </>
    );
    const first = screen.getByRole('button', { name: /First/ });
    expect(first).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('button', { name: /Second/ })).not.toHaveAttribute('aria-current');
    expect(screen.getByText('2 min ago')).toBeInTheDocument();
    await userEvent.click(first);
    expect(onPress).toHaveBeenCalledTimes(1);
  });
});

describe('shell primitives use theme tokens and have stories in every mode', () => {
  it.each(['TopBarSlot.tsx', 'SessionListRow.tsx'])('%s uses no raw palette colour', (file) => {
    const source = readFileSync(join(HERE, '..', file), 'utf8');
    expect(source).not.toMatch(
      /\b(?:bg|text|border|ring)-(?:white|black|(?:slate|gray|zinc|blue|red|green)-\d{2,3})\b/
    );
    expect(source).not.toMatch(/#[0-9a-fA-F]{3,6}\b/);
  });

  it('has a story per primitive in light and dark, glass and solid', () => {
    const stories = readFileSync(join(HERE, '..', 'ShellPrimitives.stories.tsx'), 'utf8');
    for (const name of ['TopBarSlot', 'SessionListRow'])
      for (const mode of ['DarkGlass', 'DarkSolid', 'LightGlass', 'LightSolid'])
        expect(stories).toContain(`export const ${name}${mode}`);
  });
});
