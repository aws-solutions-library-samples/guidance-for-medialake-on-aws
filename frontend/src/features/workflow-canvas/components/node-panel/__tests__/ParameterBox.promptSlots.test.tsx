/**
 * A prompt-slots box shows the slots of the prompt picked in its sibling box.
 *
 * ParameterBox is memoized and re-renders a box only when what it shows changes. The
 * prompt-slots control reads the sibling `prompt` value, so picking a prompt has to
 * re-render it even though its own `slots` value did not change.
 */

import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Key } from 'react-aria-components';
import type { NodeFieldDescriptor } from '../../../api/nodeTypes';
import { ParameterForm } from '../ParameterForm';

vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

// The real field asks the Prompt Service for the declaration; this stand-in shows
// which prompt it sees, which is all the memo decides.
vi.mock('../../fields/PromptSlotsField', () => ({
  PromptSlotsField: ({ allValues }: { allValues: Record<string, unknown> }) => {
    const ref = allValues.prompt as { promptId?: string } | undefined;
    return <p>{ref?.promptId ? `slots of ${ref.promptId}` : 'pick a prompt'}</p>;
  },
}));

const PARAMS = [
  { name: 'promptId', label: 'Prompt id', type: 'text', required: true, face: true },
  { name: 'slots', label: 'Prompt Slots', type: 'prompt_slots', required: true, default: {} },
] as unknown as NodeFieldDescriptor[];

// Stable across renders, as the panel's own context is: a new `upstream` array would
// re-render every box and hide the bug.
const CONTEXT = { upstream: [], stepLabel: () => undefined };

function Harness() {
  const [values, setValues] = useState<Record<string, unknown>>({ slots: {} });
  const [expanded, setExpanded] = useState<Set<Key>>(new Set(['required']));
  return (
    <ParameterForm
      parameters={PARAMS}
      sections={[]}
      values={values}
      pins={{}}
      onChange={(name, value) =>
        setValues((v) =>
          name === 'promptId'
            ? { ...v, prompt: { promptId: value, alias: 'latest' } }
            : { ...v, [name]: value }
        )
      }
      onUseDefault={() => {}}
      onTogglePin={() => {}}
      context={CONTEXT}
      expanded={expanded}
      onExpandedChange={setExpanded}
      focusParameter={() => {}}
    />
  );
}

describe('prompt slots box', () => {
  it('shows the slots of a prompt picked after the panel opened', async () => {
    render(<Harness />);
    expect(screen.getByText('pick a prompt')).toBeInTheDocument();

    await userEvent.type(screen.getByRole('textbox', { name: 'Prompt id' }), 'p');

    expect(await screen.findByText('slots of p')).toBeInTheDocument();
  });
});
