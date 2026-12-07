/**
 * Authoring-time enforcement of pairings the runtime refuses.
 *
 * Two QA findings, both of the same shape: the form ACCEPTED a configuration that
 * something downstream would reject, and the author only learned about it later.
 *
 * 1. `execution: sync` with a non-text modality fails at RUNTIME with
 *    422 SYNC_TEXT_ONLY from the Models service.
 * 2. An ineligible node in the map-processor picker carried an advisory
 *    "— not eligible" suffix and was freely selectable; only the deploy refused it.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ParameterFormHarness as NodeForm } from '../components/node-panel/__tests__/parameterFormHarness';
import { useWorkflowStore } from '../store';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

/** The two generate-embeddings fields whose pairing is constrained. */
const embeddingFields = (): NodeFieldDescriptor[] =>
  [
    {
      name: 'modality',
      type: 'select',
      label: 'Modality',
      required: true,
      options: [
        { value: 'video', label: 'Video' },
        { value: 'image', label: 'Image' },
        { value: 'text', label: 'Text' },
      ],
    },
    {
      name: 'execution',
      type: 'select',
      label: 'Execution',
      options: [
        { value: 'async', label: 'Asynchronous' },
        { value: 'sync', label: 'Synchronous' },
      ],
    },
  ] as unknown as NodeFieldDescriptor[];

// The trigger's accessible name folds in the SELECTED VALUE ("Video Modality"),
// so match it loosely; option names must be exact, because /Synchronous/ would
// also match "Asynchronous".
const pickOption = async (
  user: ReturnType<typeof userEvent.setup>,
  label: string,
  option: string
) => {
  await user.click(screen.getByRole('button', { name: new RegExp(label, 'i'), expanded: false }));
  await user.click(await screen.findByRole('option', { name: option }));
};

describe('ParameterForm — inline embedding is text-only', () => {
  it('rejects sync + video at authoring time and blocks submit', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <NodeForm
        fields={embeddingFields()}
        defaultValues={{ modality: 'video', execution: 'async' }}
        onSubmit={onSubmit}
      />
    );

    await pickOption(user, 'Execution', 'Synchronous');

    // The panel validates on Save, as it does for every field.
    await user.click(screen.getByRole('button', { name: /submit/i }));
    expect((await screen.findAllByText(/supports text only/i)).length).toBeGreaterThan(0);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('flags the pairing when the MODALITY is what changed', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <NodeForm
        fields={embeddingFields()}
        defaultValues={{ modality: 'text', execution: 'sync' }}
        onSubmit={onSubmit}
      />
    );

    expect(screen.queryByText(/supports text only/i)).not.toBeInTheDocument();

    // The message belongs to `execution`, a field the author has not touched —
    // it still has to appear.
    await pickOption(user, 'Modality', 'Image');
    await user.click(screen.getByRole('button', { name: /submit/i }));
    expect((await screen.findAllByText(/supports text only/i)).length).toBeGreaterThan(0);
  });

  it('clears the message once the pairing is fixed, and then submits', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <NodeForm
        fields={embeddingFields()}
        defaultValues={{ modality: 'video', execution: 'sync' }}
        onSubmit={onSubmit}
      />
    );

    await pickOption(user, 'Execution', 'Asynchronous');
    await waitFor(() => expect(screen.queryByText(/supports text only/i)).not.toBeInTheDocument());

    await user.click(screen.getByRole('button', { name: /submit/i }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });

  it('accepts sync + text', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(
      <NodeForm
        fields={embeddingFields()}
        defaultValues={{ modality: 'text', execution: 'sync' }}
        onSubmit={onSubmit}
      />
    );

    await user.click(screen.getByRole('button', { name: /submit/i }));
    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });
});

describe('CanvasNodeReferenceField — ineligible options are enforced', () => {
  const canvasNodeField = (): NodeFieldDescriptor[] =>
    [
      {
        name: 'processor_node_instance_id',
        type: 'canvas_node_reference',
        label: 'Processor Node',
        required: true,
      },
    ] as unknown as NodeFieldDescriptor[];

  const seedCanvas = () => {
    useWorkflowStore.setState({
      nodes: [
        {
          id: 'n_trigger',
          data: { alias: 'Start', nodeType: 'manual-trigger', category: 'trigger' },
        },
        { id: 'n_map', data: { alias: 'Fan Out', nodeType: 'map-items' } },
        { id: 'n_ok', data: { alias: 'Transcode', nodeType: 'transcode' } },
      ],
    } as never);
  };

  it('marks trigger and map nodes aria-disabled while keeping them visible', async () => {
    seedCanvas();
    const user = userEvent.setup();
    render(<NodeForm fields={canvasNodeField()} defaultValues={{}} onSubmit={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: /processor node/i }));

    // Visible: an author needs to see the node exists and is refused, not have
    // it silently missing from the list.
    const ineligible = await screen.findByRole('option', { name: /Fan Out/i });
    expect(ineligible).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('option', { name: /Start/i })).toHaveAttribute('aria-disabled', 'true');
    // The eligible one is selectable.
    expect(screen.getByRole('option', { name: /Transcode/i })).not.toHaveAttribute(
      'aria-disabled',
      'true'
    );
  });

  // RAC renders a hidden native <select> alongside the button so the control can
  // participate in a form; its value is the definitive committed selection.
  const committedValue = () =>
    (document.querySelector('select') as HTMLSelectElement | null)?.value ?? null;

  it('does not commit an ineligible choice when clicked', async () => {
    seedCanvas();
    const user = userEvent.setup();
    render(<NodeForm fields={canvasNodeField()} defaultValues={{}} onSubmit={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: /processor node/i }));
    await user.click(await screen.findByRole('option', { name: /Fan Out/i }));

    // Nothing was committed. (Text-based assertions are useless here: the hidden
    // native select lists every option's text whether selected or not, and the
    // trigger's accessible name is the field label regardless of value.)
    expect(committedValue()).toBe('');
  });

  it('commits an eligible choice', async () => {
    seedCanvas();
    const user = userEvent.setup();
    render(<NodeForm fields={canvasNodeField()} defaultValues={{}} onSubmit={vi.fn()} />);

    await user.click(screen.getByRole('button', { name: /processor node/i }));
    await user.click(await screen.findByRole('option', { name: /Transcode/i }));

    // Disabling is specific to ineligible options, not a broken picker.
    await waitFor(() => expect(committedValue()).toBe('n_ok'));
  });

  it('explains why some options are refused', async () => {
    seedCanvas();
    render(<NodeForm fields={canvasNodeField()} defaultValues={{}} onSubmit={vi.fn()} />);
    expect(screen.getByText(/cannot be selected/i)).toBeInTheDocument();
  });
});
