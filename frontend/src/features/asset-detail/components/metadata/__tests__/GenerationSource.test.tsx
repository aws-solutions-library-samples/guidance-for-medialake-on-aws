/**
 * GenerationSource — the recorded prompt line, from the version's provenance stamp.
 *
 * Every label is the name AS IT WAS when the version was written (`nameAtWrite`),
 * with no catalog lookup; a value merged from two prompts shows both; the line
 * wraps instead of truncating in a narrow panel.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { GenerationSource } from '../GenerationSource';
import type { Provenance } from '@/shared/provenance/types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

vi.mock('@/features/prompts/components/PromptProvenancePanel', () => ({
  PromptProvenancePanel: () => null,
}));

const MODEL = {
  kind: 'model' as const,
  id: 'mdl',
  coordinate: 'bedrock/claude',
  nameAtWrite: 'Claude',
};

function stamp(contributions: Provenance['contributions']): Provenance {
  return {
    origin: 'pipeline',
    actor: { kind: 'pipeline', id: 'pipe-1' },
    contributions,
    derivedFrom: [],
    writtenAt: '2026-10-02T21:20:30.000Z',
  };
}

const LONG = stamp([
  {
    role: 'segmentation',
    invocationId: 'inv-1',
    assurance: 'asserted',
    model: MODEL,
    prompt: {
      kind: 'prompt',
      id: '01M3LONG',
      version: 12,
      coordinate: 'a-very-long-prompt-slug-that-will-not-fit-a-narrow-panel',
      nameAtWrite: '',
    },
    hops: 3,
    sourceStep: 'analyze_collect_with_a_long_alias',
  },
]);

describe('GenerationSource', () => {
  it('wraps instead of truncating the prompt and the hop note', () => {
    render(<GenerationSource provenance={LONG} data-testid="g" />);
    const line = screen.getByTestId('g');
    expect(line.className).toContain('flex-wrap');
    const pill = screen.getByTestId('g-pill');
    const via = screen.getByTestId('g-via');
    for (const el of [line, pill, via]) expect(el.className).not.toContain('truncate');
    // No name was recorded: the coordinate (slug) stands in, never a lookup.
    expect(pill).toHaveTextContent('a-very-long-prompt-slug-that-will-not-fit-a-narrow-panel v12');
    expect(via).toHaveTextContent('analyze_collect_with_a_long_alias');
  });

  it('renders nothing without a prompt contribution', () => {
    const modelOnly = stamp([
      { role: 'embedding', invocationId: 'inv-e', assurance: 'asserted', model: MODEL },
    ]);
    const { container } = render(<GenerationSource provenance={modelOnly} />);
    expect(container).toBeEmptyDOMElement();
    const { container: none } = render(<GenerationSource provenance={null} />);
    expect(none).toBeEmptyDOMElement();
  });

  it('shows the name as it was when written, with the id in the tooltip', () => {
    render(
      <GenerationSource
        provenance={stamp([
          {
            role: 'interview-extraction',
            invocationId: 'inv-1',
            assurance: 'asserted',
            model: MODEL,
            prompt: {
              kind: 'prompt',
              id: '01M3PPVAXFVHQ7FSFF63G1QP4R',
              version: 1,
              nameAtWrite: 'Dialogue Interview Extraction',
            },
          },
        ])}
        data-testid="gen"
      />
    );
    const pill = screen.getByTestId('gen-pill');
    expect(pill).toHaveTextContent('Dialogue Interview Extraction v1');
    expect(pill.getAttribute('title')).toContain('01M3PPVAXFVHQ7FSFF63G1QP4R v1');
    expect(pill.getAttribute('title')).toContain('interview-extraction');
  });

  it('shows every prompt of a merged value', () => {
    render(
      <GenerationSource
        provenance={stamp([
          {
            role: 'interview-extraction',
            invocationId: 'inv-1',
            assurance: 'asserted',
            model: MODEL,
            prompt: { kind: 'prompt', id: '01M3A', version: 1, nameAtWrite: 'Dialogue' },
          },
          {
            role: 'on-screen-text',
            invocationId: 'inv-2',
            assurance: 'asserted',
            model: MODEL,
            prompt: { kind: 'prompt', id: '01M3B', version: 2, nameAtWrite: 'Lower Third' },
          },
        ])}
        data-testid="fan"
      />
    );
    expect(screen.getByTestId('fan')).toHaveTextContent('DETAIL.SHELL.METADATA.PROMPTS_LABEL');
    expect(screen.getByTestId('fan-pill')).toHaveTextContent('Dialogue v1');
    expect(screen.getByTestId('fan-pill-2')).toHaveTextContent('Lower Third v2');
  });

  it('shows one pill per prompt with how many calls it answered', () => {
    const lowerThird = (n: number) => ({
      role: 'analyze-image',
      invocationId: `inv-lt-${n}`,
      assurance: 'asserted' as const,
      model: MODEL,
      hops: '3' as unknown as number,
      sourceStep: 'map_read__chunk',
      prompt: { kind: 'prompt' as const, id: '01M3B', version: 1, nameAtWrite: 'Lower Third' },
    });
    render(
      <GenerationSource
        provenance={stamp([
          {
            role: 'interview-extraction',
            invocationId: 'inv-1',
            assurance: 'asserted',
            model: MODEL,
            prompt: { kind: 'prompt', id: '01M3A', version: 1, nameAtWrite: 'Dialogue' },
          },
          lowerThird(1),
          lowerThird(2),
          lowerThird(3),
        ])}
        data-testid="many"
      />
    );
    expect(screen.getByTestId('many-pill')).toHaveTextContent('Dialogue v1');
    expect(screen.getByTestId('many-pill-2')).toHaveTextContent('Lower Third v1');
    expect(screen.queryByTestId('many-pill-3')).toBeNull();
    expect(screen.getByTestId('many-pill-2-calls')).toHaveTextContent('PROMPT_CALLS 3');
    // A stringified hop count still reads as a number.
    expect(screen.getByTestId('many')).toHaveTextContent('PROMPT_VIA_STEP map_read__chunk 3');
  });
});
