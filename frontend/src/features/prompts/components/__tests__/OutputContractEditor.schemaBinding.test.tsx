/**
 * A schema-bound segment definition is authored as field guidance, not as fields.
 *
 * Its `fields` are derived at publish from the block it names, so the editor offers the
 * guidance JSON instead of the fields JSON, and clearing the namespace unbinds it.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('../SchemaRefPicker', () => ({ SchemaRefPicker: () => null }));

import { OutputContractEditor } from '../OutputContractEditor';
import { SegmentDefinitionsSection } from '../SegmentDefinitionsSection';
import { forTimeSource } from '../../utils/editorModel';
import type { EditorOutputContract } from '../../utils/editorModel';

function contract(binding: boolean): EditorOutputContract {
  return {
    schemaRef: null,
    jsonSchema: null,
    enforcementMode: 'segment_definition_array',
    onUnsupported: 'reject_destination',
    passCount: 1,
    segmentDefinitions: [
      {
        key: 'segdef-1',
        value: {
          name: 'news_story',
          prompt: 'Split into stories.',
          ...(binding
            ? {
                schemaBinding: { namespace: 'editorial.stories' },
                fieldGuidance: { headline: 'A ticker headline' },
              }
            : { fields: { headline: { type: 'string' } } }),
        },
      },
    ],
  } as EditorOutputContract;
}

describe('schema-bound segment definitions', () => {
  it('offers field guidance instead of fields when a block is named', async () => {
    render(
      <SegmentDefinitionsSection
        contract={contract(true)}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ }));
    expect(screen.getByText('EDITOR.DEFINITION_FIELD_GUIDANCE')).toBeInTheDocument();
    expect(screen.queryByText('EDITOR.DEFINITION_FIELDS')).not.toBeInTheDocument();
    expect(screen.getByDisplayValue('editorial.stories')).toBeInTheDocument();
  });

  it('offers fields for an unbound definition', async () => {
    render(
      <SegmentDefinitionsSection
        contract={contract(false)}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ }));
    expect(screen.getByText('EDITOR.DEFINITION_FIELDS')).toBeInTheDocument();
    expect(screen.queryByText('EDITOR.DEFINITION_FIELD_GUIDANCE')).not.toBeInTheDocument();
  });

  it('clearing the namespace unbinds the definition', async () => {
    const onChange = vi.fn();
    render(
      <SegmentDefinitionsSection
        contract={contract(true)}
        onChange={onChange}
        onJsonValidityChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ }));
    await userEvent.clear(screen.getByDisplayValue('editorial.stories'));
    const last = onChange.mock.calls[onChange.mock.calls.length - 1][0] as EditorOutputContract;
    expect(last.segmentDefinitions[0].value.schemaBinding).toBeNull();
  });

  it('starts collapsed and names Pegasus 1.5 as the only model that supports it', () => {
    render(
      <SegmentDefinitionsSection
        contract={contract(true)}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    const toggle = screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByText('EDITOR.SEGMENT_DEFINITIONS_SECTION_HINT')).toBeInTheDocument();
    expect(screen.queryByText('EDITOR.DEFINITION_FIELD_GUIDANCE')).not.toBeInTheDocument();
  });

  it('switches a prompt without a contract into segmentation', async () => {
    const onChange = vi.fn();
    render(
      <SegmentDefinitionsSection
        contract={null}
        onChange={onChange}
        onJsonValidityChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ }));
    await userEvent.click(screen.getByText('EDITOR.SEGMENT_DEFINITIONS_START'));
    const next = onChange.mock.calls[0][0] as EditorOutputContract;
    expect(next.enforcementMode).toBe('segment_definition_array');
    expect(next.segmentDefinitions).toHaveLength(1);
    expect(next.passCount).toBe(1);
  });

  it('points the output contract card at the section instead of editing definitions there', () => {
    render(
      <OutputContractEditor
        contract={contract(true)}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('segment-definitions-pointer')).toBeInTheDocument();
    // All definitions are bound, so the schema is derived rather than typed.
    expect(screen.getByTestId('output-schema-derived')).toBeInTheDocument();
    expect(screen.queryByText('EDITOR.DEFINITION_FIELD_GUIDANCE')).not.toBeInTheDocument();
  });
});

describe('transcript timelines', () => {
  const transcript = (): EditorOutputContract => ({
    ...contract(true),
    enforcementMode: 'native_structured_output',
    timeSource: 'transcript_cues',
  });

  it('shows the transcript time source, coverage and no per-pass token budget', async () => {
    render(
      <SegmentDefinitionsSection
        contract={transcript()}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    await userEvent.click(screen.getByRole('button', { name: /SEGMENT_DEFINITIONS_SECTION/ }));
    expect(screen.getByText('EDITOR.TIME_SOURCE_TRANSCRIPT_HINT')).toBeInTheDocument();
    expect(screen.getByText('EDITOR.TRANSCRIPT_RULES_GENERATED')).toBeInTheDocument();
    expect(screen.getAllByText('EDITOR.COVERAGE').length).toBeGreaterThan(0);
    expect(screen.queryByText('EDITOR.MAX_TOKENS')).not.toBeInTheDocument();
    expect(screen.getByText('EDITOR.SEGMENT_DEFINITIONS_HINT_TRANSCRIPT')).toBeInTheDocument();
    expect(screen.queryByText(/PASS_COUNT_DERIVED/)).not.toBeInTheDocument();
  });

  it('switching the time source rewrites the contract for that method', () => {
    const video = forTimeSource(transcript(), 'video_model');
    expect(video.enforcementMode).toBe('segment_definition_array');
    expect(video.passCount).toBe(1);
    const back = forTimeSource({ ...video, jsonSchema: { type: 'object' } }, 'transcript_cues');
    expect(back).toMatchObject({
      timeSource: 'transcript_cues',
      enforcementMode: 'native_structured_output',
      passCount: 1,
      jsonSchema: null,
      schemaRef: null,
    });
  });

  it('the contract card says the answer schema is generated', () => {
    render(
      <OutputContractEditor
        contract={transcript()}
        onChange={vi.fn()}
        onJsonValidityChange={vi.fn()}
      />
    );
    expect(screen.getByTestId('output-schema-generated')).toBeInTheDocument();
    expect(screen.getByTestId('segment-definitions-pointer')).toBeInTheDocument();
  });
});
