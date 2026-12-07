/** EntityProvenance — the entity's creation stamp in its header. */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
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

const { EntityProvenance } = await import('../EntityProvenance');

const model = {
  kind: 'model' as const,
  id: 'm',
  coordinate: 'bedrock/claude',
  nameAtWrite: 'Claude',
};
const pipelineStamp: Provenance = {
  origin: 'pipeline',
  actor: { kind: 'pipeline', id: 'p-1' },
  writerRun: {
    executionId: 'exec-1',
    nodeRunId: 'nr-1',
    pipeline: { kind: 'pipeline', id: 'p-1', nameAtWrite: 'News-Interview-Lower-Third' },
    node: { kind: 'node', id: 'collect-entities', nameAtWrite: 'collect-entities' },
  },
  contributions: [
    {
      role: 'analyze-text',
      invocationId: 'i-1',
      assurance: 'asserted',
      model,
      prompt: {
        kind: 'prompt',
        id: 'p1',
        version: 1,
        nameAtWrite: 'Dialogue Interview Extraction',
      },
    },
    {
      role: 'analyze-image',
      invocationId: 'i-2',
      assurance: 'asserted',
      model,
      prompt: { kind: 'prompt', id: 'p2', version: 1, nameAtWrite: 'Lower Third Extraction' },
    },
  ],
  derivedFrom: [],
  writtenAt: 't',
};

afterEach(cleanup);

describe('EntityProvenance', () => {
  it('names the pipeline as it was called and every prompt that named the entity', () => {
    render(<EntityProvenance provenance={pipelineStamp} />);
    expect(screen.getByTestId('entity-provenance-writer')).toHaveTextContent(
      'News-Interview-Lower-Third'
    );
    expect(screen.getByTestId('entity-provenance-generation-pill')).toHaveTextContent(
      'Dialogue Interview Extraction v1'
    );
    expect(screen.getByTestId('entity-provenance-generation-pill-2')).toHaveTextContent(
      'Lower Third Extraction v1'
    );
  });

  it('names an agent as the writer, and leaves a person to the header', () => {
    render(
      <EntityProvenance
        provenance={{
          origin: 'agent',
          actor: { kind: 'agent', id: 'a-1' },
          agentRun: {
            invocationId: 'inv',
            agent: { kind: 'agent', id: 'a-1', nameAtWrite: 'Assistant' },
          },
          contributions: [],
          derivedFrom: [],
          writtenAt: 't',
        }}
      />
    );
    expect(screen.getByTestId('entity-provenance-writer')).toHaveTextContent('Assistant');
    cleanup();
    render(
      <EntityProvenance
        provenance={{
          origin: 'user',
          actor: { kind: 'user', id: 'u-1' },
          contributions: [],
          derivedFrom: [],
          writtenAt: 't',
        }}
      />
    );
    expect(screen.queryByTestId('entity-provenance-writer')).toBeNull();
  });

  it('renders nothing for an entity created before stamping', () => {
    const { container } = render(<EntityProvenance provenance={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
