/**
 * SegmentedGroup & Segment — the single-select control group.
 *
 * What is worth testing here is not the styling; it is the set of claims the
 * primitive exists to make, each of which replaced a spelling that shipped and was
 * wrong:
 *
 * - it reports `radiogroup` / `radio`, so a reader hears "1 of N, selected";
 * - it carries NEITHER `aria-pressed` (which reports `false` on the active member
 *   whenever a sibling is read) NOR `aria-current` (a navigation-set marker that
 *   shipping VoiceOver does not surface on a control, leaving fill colour alone to
 *   carry the state — WCAG 1.4.1);
 * - it is ONE tab stop with arrow-key traversal inside;
 * - selection is carried by the input's `checked`, not by an ARIA mirror of it.
 *
 * The `Button role="radio"` probe is pinned too. That is the reason this primitive
 * exists rather than a prop on `Button`, and it is a fact about RAC's DOM-prop
 * filtering — exactly the kind of thing a dependency bump changes silently.
 */

import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Segment, SegmentedGroup } from '../SegmentedGroup';
import { Button } from '../Button';

function renderGroup(props: { value?: string; onChange?: (v: string) => void } = {}) {
  return render(
    <SegmentedGroup aria-label="View mode" value={props.value ?? 'graph'} onChange={props.onChange}>
      <Segment value="graph" data-testid="seg-graph">
        Graph
      </Segment>
      <Segment value="list" data-testid="seg-list">
        List
      </Segment>
    </SegmentedGroup>
  );
}

describe('SegmentedGroup', () => {
  it('reports a named, horizontal radiogroup', () => {
    renderGroup();
    const group = screen.getByRole('radiogroup', { name: 'View mode' });
    // Horizontal is not cosmetic: RAC surfaces it as `aria-orientation`, which is
    // what tells a reader to expect Left/Right rather than Up/Down.
    expect(group).toHaveAttribute('aria-orientation', 'horizontal');
    expect(within(group).getAllByRole('radio')).toHaveLength(2);
  });

  it('marks the selected segment with checked, not with an ARIA mirror of it', () => {
    renderGroup({ value: 'list' });
    expect(screen.getByRole('radio', { name: 'Graph' })).not.toBeChecked();
    expect(screen.getByRole('radio', { name: 'List' })).toBeChecked();
  });

  it('carries neither aria-pressed nor aria-current on any segment', () => {
    renderGroup();
    for (const name of ['Graph', 'List']) {
      const radio = screen.getByRole('radio', { name });
      expect(radio).not.toHaveAttribute('aria-pressed');
      expect(radio).not.toHaveAttribute('aria-current');
    }
  });

  it('reports the chosen value on click', async () => {
    const onChange = vi.fn();
    renderGroup({ onChange });
    await userEvent.click(screen.getByRole('radio', { name: 'List' }));
    expect(onChange).toHaveBeenCalledWith('list');
  });

  it('is ONE tab stop, with the arrow keys moving inside the group', async () => {
    // The behaviour the pattern buys, and the reason it is not N buttons: a reader
    // is not made to walk every option to get past the control.
    const onChange = vi.fn();
    render(
      <>
        <button type="button">before</button>
        <SegmentedGroup aria-label="View mode" value="graph" onChange={onChange}>
          <Segment value="graph">Graph</Segment>
          <Segment value="list">List</Segment>
        </SegmentedGroup>
        <button type="button">after</button>
      </>
    );

    screen.getByRole('button', { name: 'before' }).focus();
    await userEvent.tab();
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'Graph' }));

    // ArrowRight both moves focus AND commits, which is what makes the group usable
    // without a second keystroke.
    await userEvent.keyboard('{ArrowRight}');
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'List' }));
    expect(onChange).toHaveBeenCalledWith('list');

    // One stop: the next Tab leaves the group rather than reaching the other radio.
    await userEvent.tab();
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'after' }));
  });

  it('the tab stop is the SELECTED segment, not the first one', async () => {
    render(
      <>
        <button type="button">before</button>
        <SegmentedGroup aria-label="View mode" value="list">
          <Segment value="graph">Graph</Segment>
          <Segment value="list">List</Segment>
        </SegmentedGroup>
      </>
    );
    screen.getByRole('button', { name: 'before' }).focus();
    await userEvent.tab();
    // Roving tabindex. Asserted because it looks like a tab-order regression when
    // read off a snapshot, and it is the pattern working.
    expect(document.activeElement).toBe(screen.getByRole('radio', { name: 'List' }));
  });

  it('does not report a disabled segment as selectable', async () => {
    const onChange = vi.fn();
    render(
      <SegmentedGroup aria-label="View mode" value="graph" onChange={onChange}>
        <Segment value="graph">Graph</Segment>
        <Segment value="list" isDisabled>
          List
        </Segment>
      </SegmentedGroup>
    );
    await userEvent.click(screen.getByRole('radio', { name: 'List' }));
    expect(onChange).not.toHaveBeenCalled();
  });

  it('puts the focus ring on the visible wrapper, not the clipped input', async () => {
    // A ring on a 1px clipped element is invisible, and a segmented control with no
    // visible focus is unusable by the very keyboard traversal it exists to provide.
    renderGroup();
    screen.getByRole('radio', { name: 'Graph' }).focus();
    await userEvent.keyboard('{ArrowRight}');
    const label = screen.getByTestId('seg-list');
    expect(label.className).toContain('ring-2');
  });
});

describe('why this is not a Button prop', () => {
  it('Button refuses role/aria-checked at the type level AND drops them at runtime', () => {
    // Two layers, and both matter. `ButtonProps` does not include `role`, so the
    // spelling is a compile error — hence the cast, which is the point rather than a
    // convenience. And even forced past the compiler, RAC filters both attributes out
    // of the DOM props, so neither reaches the element.
    //
    // This is the measurement the primitive was built on. If a dependency bump ever
    // changes it, this fails rather than leaving a redundant primitive nobody
    // re-examines.
    const forced = { role: 'radio', 'aria-checked': 'true' } as Record<string, unknown>;
    render(
      <Button data-testid="btn" {...forced}>
        Graph
      </Button>
    );
    const button = screen.getByTestId('btn');
    expect(button).not.toHaveAttribute('role', 'radio');
    expect(button).not.toHaveAttribute('aria-checked');
  });
});
