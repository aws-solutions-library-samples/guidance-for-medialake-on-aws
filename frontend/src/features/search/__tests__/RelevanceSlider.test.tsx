/**
 * RelevanceSlider — the control, and the three things it must say.
 *
 * The slider's value is a FRACTION of the top hit's score, never a raw score: the
 * underlying numbers are RRF-fused, so their magnitude tracks channel count and rank
 * depth rather than match quality. Showing "0.0241" would be showing an implementation
 * detail nobody can act on, which is why the end labels and the hidden-count carry the
 * whole affordance and no number is rendered.
 */

import { describe, expect, it, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { RelevanceSlider } from '../components/RelevanceSlider';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join('|')}` : key,
  }),
}));

afterEach(() => cleanup());

describe('the control', () => {
  it('is a labelled slider, not a numeric input', () => {
    render(<RelevanceSlider value={0.35} onChange={vi.fn()} />);

    const slider = screen.getByRole('slider');
    expect(slider).toBeInTheDocument();
    // Named for screen readers even though no visible label is rendered — the visible
    // affordance is the low/high pair, which a screen reader reaches separately.
    expect(screen.getByTestId('relevance-slider')).toBeInTheDocument();
  });

  it('anchors low relevance left and high relevance right', () => {
    // The direction IS the instruction. Without it the control is a bare track and the
    // user has to drag it to discover which way makes the list longer.
    render(<RelevanceSlider value={0.35} onChange={vi.fn()} />);

    expect(screen.getByText('RELEVANCE.LOW')).toBeInTheDocument();
    expect(screen.getByText('RELEVANCE.HIGH')).toBeInTheDocument();
  });

  it('never renders the underlying score', () => {
    // Guards against reinstating the primitive's `label`, which makes it render a value
    // readout beside the track.
    render(<RelevanceSlider value={0.35} onChange={vi.fn()} />);

    expect(screen.queryByText('0.35')).not.toBeInTheDocument();
  });
});

describe('what it reports back', () => {
  it('says how many rows the gate is hiding', () => {
    // The feedback that closes the loop: the user drags, and the consequence is stated
    // where they are already looking rather than in a status line elsewhere.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={13} />);

    expect(screen.getByTestId('relevance-slider-hidden').textContent).toContain('13');
  });

  it('says it is showing everything at the low end', () => {
    // The explicit contract of the low position, stated rather than implied by an absence.
    render(<RelevanceSlider value={0} onChange={vi.fn()} hidden={0} />);

    expect(screen.getByTestId('relevance-slider-showing-all')).toBeInTheDocument();
    expect(screen.queryByTestId('relevance-slider-hidden')).not.toBeInTheDocument();
  });

  it('reports nothing hidden when the gate ran and found no weak rows', () => {
    // Distinct from the low end: the gate DID run, it just cut nothing. Printing
    // "0 hidden" would read as "nothing was weak" — true here, but the caller passes 0 for
    // "did not run" too, so the control stays silent rather than guessing which it was.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={0} />);

    expect(screen.queryByTestId('relevance-slider-hidden')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relevance-slider-showing-all')).not.toBeInTheDocument();
  });

  it('explains itself instead of going dead under a non-relevance sort', () => {
    // A score threshold would cut rows from the middle of a date ordering the user chose.
    // Disabling silently makes the control look broken, so it names the reason.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={9} disabled />);

    expect(screen.getByTestId('relevance-slider-disabled')).toBeInTheDocument();
    // ...and does not claim to be hiding anything while stood down.
    expect(screen.queryByTestId('relevance-slider-hidden')).not.toBeInTheDocument();
    expect(screen.getByRole('slider')).toBeDisabled();
  });
});

describe('the layout keeps the control to two lines', () => {
  const labelOf = (key: string) =>
    screen.getAllByText(key).find((n) => n.tagName === 'SPAN') as HTMLElement;

  it('flanks the track with the end labels rather than stacking them beneath it', () => {
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={3} />);

    const low = labelOf('RELEVANCE.LOW');
    const high = labelOf('RELEVANCE.HIGH');
    // Columns 1 and 3, with the track between them. Asserted on placement rather than on
    // document order because both orders read the same in the DOM.
    expect(low.className).toContain('col-start-1');
    expect(high.className).toContain('col-start-3');
    expect(low.className).toContain('row-start-2');
    expect(high.className).toContain('row-start-2');
  });

  it('centres the hidden-count on the TRACK, not on the whole control', () => {
    // The end labels are unequal widths, and differ again per locale, so centring against
    // the full row would sit the message off the thumb's midpoint. It has to occupy the
    // slider's own column.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={3} />);

    const message = screen.getByTestId('relevance-slider-hidden');
    expect(message.className).toContain('col-start-2');
    expect(message.className).toContain('row-start-1');
    expect(message.className).toContain('text-center');
  });

  it('keeps every label on one line', () => {
    // The regression this guards: in a narrow column "Low relevance" wrapped to two lines,
    // turning a one-line control into three and pushing the header taller.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={3} />);

    for (const node of [
      labelOf('RELEVANCE.LOW'),
      labelOf('RELEVANCE.HIGH'),
      screen.getByTestId('relevance-slider-hidden'),
    ]) {
      expect(node.className).toContain('whitespace-nowrap');
    }
  });

  it('reserves the message row even with nothing to say, so the header cannot jump', () => {
    // value above SHOW_ALL, nothing hidden, not disabled — the one state with no message.
    const { container } = render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={0} />);

    expect(screen.queryByTestId('relevance-slider-hidden')).not.toBeInTheDocument();
    expect(screen.queryByTestId('relevance-slider-showing-all')).not.toBeInTheDocument();
    // The slot itself is still there, holding its line of height.
    const slot = container.querySelector('.col-start-2.row-start-1');
    expect(slot).not.toBeNull();
    expect(slot?.className).toContain('h-3.5');
  });
});

describe('the feedback is announced, not only drawn', () => {
  it('describes the slider with the message so a screen reader hears the consequence', () => {
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={3} />);

    const slider = screen.getByRole('slider');
    const message = screen.getByTestId('relevance-slider-hidden');
    const describedBy = slider.getAttribute('aria-describedby');

    expect(describedBy).toBeTruthy();
    expect(message.id).toBe(describedBy);
    // Reported on change too, politely, so stepping the slider does not leave the count behind.
    expect(message.getAttribute('aria-live')).toBe('polite');
  });

  it('describes the slider with the REASON when the control is dead', () => {
    // A disabled slider that says nothing reads as broken. This is the case where the
    // description matters most, because the value alone explains nothing.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} disabled />);

    const slider = screen.getByRole('slider');
    const reason = screen.getByTestId('relevance-slider-disabled');
    expect(slider.getAttribute('aria-describedby')).toBe(reason.id);
  });

  it('claims no description when there is nothing to say', () => {
    // Pointing aria-describedby at the empty reserved slot would announce a description
    // the control does not have. react-aria emits the attribute as an empty string rather
    // than omitting it, so the contract under test is that it references NO element — an
    // empty IDREF list, which announces nothing.
    render(<RelevanceSlider value={0.5} onChange={vi.fn()} hidden={0} />);

    const describedBy = screen.getByRole('slider').getAttribute('aria-describedby');
    expect(describedBy ?? '').toBe('');
  });
});
