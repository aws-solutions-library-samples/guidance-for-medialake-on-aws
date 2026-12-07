/**
 * The Parameters tab body: groups and tiers, the box (chips, default, Use default, pin,
 * help, status words), fixed facts with their jump, and the reference chip.
 */

import { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Key } from 'react-aria-components';
import type { NodeFieldDescriptor } from '../../../api/nodeTypes';
import type { ReferenceFinding } from '../../../utils/referenceStatus';
import type { UpstreamNode } from '../../ReferencePicker';
import { ParameterForm, type ParameterFormProps } from '../ParameterForm';

vi.mock('@/shared/components/editor', () => ({
  CodeEditor: () => <textarea />,
  JsonEditor: () => <textarea />,
}));

const p = (d: Partial<NodeFieldDescriptor> & { name: string }) =>
  ({ type: 'text', label: d.name, required: false, ...d }) as NodeFieldDescriptor;

const PARAMS: NodeFieldDescriptor[] = [
  p({
    name: 'modality',
    label: 'Modality',
    type: 'select',
    required: true,
    default: 'image',
    face: true,
    options: [
      { value: 'image', label: 'Image' },
      { value: 'text', label: 'Text' },
    ],
  } as never),
  p({
    name: 'text',
    label: 'Text',
    type: 'textarea',
    section: 'input',
    help: 'The text to embed.',
    description: 'The text to embed. Up to 50,000 characters, sent as one request.',
    requiredWhen: { field: 'modality', equals: 'text' },
    appliesWhen: { field: 'modality', equals: 'text' },
    notApplicableReason: 'Only for Text',
  }),
  p({ name: 'url', label: 'URL', required: true }),
  p({ name: 'dimension', label: 'Dimension', type: 'number', section: 'vectors', default: 512 }),
  p({ name: 'retries', label: 'Retries', type: 'number', default: 3 }),
];
const SECTIONS = [
  { id: 'input', title: 'What to embed' },
  { id: 'vectors', title: 'Vectors' },
];

const upstream: UpstreamNode[] = [
  {
    id: 'n1',
    alias: 'on_proxy',
    label: 'On proxy',
    nodeType: 'manual-trigger',
    fields: [{ path: 'asset_id', type: 'string', description: 'The asset' }],
    undeclared: false,
    kindColor: '#000',
  },
];

function Harness(props: Partial<ParameterFormProps> & { initial?: Record<string, unknown> }) {
  const [values, setValues] = useState<Record<string, unknown>>(
    props.initial ?? { modality: 'image', dimension: 512, retries: 3 }
  );
  const [pins, setPins] = useState<Record<string, boolean>>({});
  const [expanded, setExpanded] = useState<Set<Key>>(new Set(['required']));
  return (
    <ParameterForm
      parameters={PARAMS}
      sections={SECTIONS}
      values={values}
      pins={pins}
      onChange={(name, value) => setValues((v) => ({ ...v, [name]: value }))}
      onUseDefault={(name) =>
        setValues((v) => ({ ...v, [name]: PARAMS.find((x) => x.name === name)!.default }))
      }
      onTogglePin={(name) =>
        setPins((cur) => ({ ...cur, [name]: !(cur[name] ?? name === 'modality') }))
      }
      context={{ upstream, stepLabel: (alias) => (alias === 'on_proxy' ? 'On proxy' : undefined) }}
      expanded={expanded}
      onExpandedChange={setExpanded}
      focusParameter={() => {}}
      {...props}
    />
  );
}

const group = (name: RegExp) => screen.getByRole('button', { name });

describe('groups', () => {
  it('lists Required open, then the sections and Other options closed', () => {
    render(<Harness />);
    expect(group(/^Required/)).toHaveAttribute('aria-expanded', 'true');
    expect(group(/^What to embed/)).toHaveAttribute('aria-expanded', 'false');
    expect(group(/^Vectors/)).toHaveAttribute('aria-expanded', 'false');
    expect(group(/^Other options/)).toHaveAttribute('aria-expanded', 'false');
  });

  it('marks a Required group with a required field not set', () => {
    render(<Harness />);
    expect(group(/^Required/)).toHaveTextContent('1 required not set');
  });

  it("names a closed group's changed values in its summary", () => {
    render(<Harness initial={{ modality: 'image', dimension: 1024, retries: 3 }} />);
    expect(group(/^Vectors/)).toHaveTextContent('Changed: Dimension: 1024');
  });

  it('says a group of facts has nothing to set, with the reason', () => {
    render(<Harness />);
    expect(group(/^What to embed/)).toHaveTextContent('Nothing to set: Only for Text');
  });
});

describe('the box', () => {
  it('marks Pre-filled with its default, and Must set with No default', () => {
    render(<Harness />);
    const modality = screen.getByRole('group', { name: 'Modality' });
    expect(within(modality).getByText('Pre-filled')).toBeInTheDocument();
    expect(within(modality).getByText('Default: Image')).toBeInTheDocument();
    const url = screen.getByRole('group', { name: 'URL' });
    expect(within(url).getByText('Must set')).toBeInTheDocument();
    expect(within(url).getAllByText('No default').length).toBeGreaterThan(0);
  });

  it('lists the status words first in the control description', () => {
    render(<Harness />);
    const input = within(screen.getByRole('group', { name: 'URL' })).getByRole('textbox', {
      name: 'URL',
    });
    const first = input.getAttribute('aria-describedby')!.split(' ')[0]!;
    expect(document.getElementById(first)).toHaveTextContent('Required, No default');
  });

  it('shows Changed and Use default once the value differs, and Use default restores it', async () => {
    const user = userEvent.setup();
    render(<Harness initial={{ modality: 'image', dimension: 512, retries: 5 }} />);
    await user.click(group(/^Other options/));
    const box = screen.getByRole('group', { name: 'Retries' });
    expect(within(box).getByText('Changed')).toBeInTheDocument();
    await user.click(within(box).getByRole('button', { name: 'Use default for Retries' }));
    expect(within(box).queryByText('Changed')).not.toBeInTheDocument();
    expect(within(box).getByRole('spinbutton')).toHaveValue(3);
  });

  it('has a pin with a constant name and aria-pressed', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const pin = screen.getByRole('button', { name: 'Show Modality on node' });
    expect(pin).toHaveAttribute('aria-pressed', 'true');
    await user.click(pin);
    expect(screen.getByRole('button', { name: 'Show Modality on node' })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
  });

  it('turns a conditional field into Required with the reason when its condition holds', () => {
    render(<Harness initial={{ modality: 'text', dimension: 512, retries: 3 }} />);
    const box = screen.getByRole('group', { name: 'Text' });
    expect(within(box).getByText('Must set')).toBeInTheDocument();
    expect(within(box).getByText(/Required when Modality is Text/)).toBeInTheDocument();
  });

  it('shows the help line and opens the description with More', async () => {
    const user = userEvent.setup();
    render(<Harness initial={{ modality: 'text', dimension: 512, retries: 3 }} />);
    const box = screen.getByRole('group', { name: 'Text' });
    expect(within(box).getByText(/The text to embed\.$/)).toBeInTheDocument();
    await user.click(within(box).getByRole('button', { name: 'More' }));
    expect(within(box).getByText(/Up to 50,000 characters/)).toBeInTheDocument();
  });

  it('shows an error with its chip and in the status words', () => {
    render(<Harness errors={{ url: 'URL is required.' }} />);
    const box = screen.getByRole('group', { name: 'URL' });
    expect(within(box).getByText('Error')).toBeInTheDocument();
    expect(box).toHaveAttribute('data-status', 'error');
    const input = within(box).getByRole('textbox', { name: 'URL' });
    const first = input.getAttribute('aria-describedby')!.split(' ')[0]!;
    expect(document.getElementById(first)).toHaveTextContent('Error: URL is required.');
  });
});

describe('fixed facts', () => {
  it('renders a parameter that does not apply as a fact with Change <field>', async () => {
    const user = userEvent.setup();
    const focusParameter = vi.fn();
    render(<Harness focusParameter={focusParameter} />);
    await user.click(group(/^What to embed/));
    const fact = screen.getByRole('group', { name: 'Text' });
    expect(within(fact).getByText('Fixed')).toBeInTheDocument();
    expect(within(fact).getByText('Not used')).toBeInTheDocument();
    expect(within(fact).queryByRole('textbox')).not.toBeInTheDocument();
    await user.click(within(fact).getByRole('button', { name: 'Change Modality' }));
    expect(focusParameter).toHaveBeenCalledWith('modality');
  });
});

describe('reference chip', () => {
  it('shows a single reference as a chip; Clear empties it and focuses the input', async () => {
    const user = userEvent.setup();
    render(<Harness initial={{ modality: 'image', url: '{{nodes.on_proxy.output.asset_id}}' }} />);
    const chip = screen.getByRole('group', { name: 'Reference: On proxy, asset_id' });
    expect(chip).toHaveTextContent('On proxy›asset_id');
    await user.click(within(chip).getByRole('button', { name: 'Clear reference' }));
    const input = screen.getByRole('textbox', { name: 'URL' });
    expect(input).toHaveValue('');
    expect(input).toHaveFocus();
  });

  it('replaces the reference on a chip and appends to a template', async () => {
    const user = userEvent.setup();
    const { unmount } = render(
      <Harness initial={{ modality: 'image', url: '{{nodes.on_proxy.output.other}}' }} />
    );
    await user.click(screen.getByRole('button', { name: 'Insert reference' }));
    await user.click(screen.getAllByRole('button', { name: /asset_id/ })[0]!);
    expect(
      screen.getByRole('group', { name: 'Reference: On proxy, asset_id' })
    ).toBeInTheDocument();
    unmount();

    render(<Harness initial={{ modality: 'image', url: 's3://bucket/' }} />);
    await user.click(screen.getByRole('button', { name: 'Insert reference' }));
    await user.click(screen.getAllByRole('button', { name: /asset_id/ })[0]!);
    expect(screen.getByRole('textbox', { name: 'URL' })).toHaveValue(
      's3://bucket/{{nodes.on_proxy.output.asset_id}}'
    );
  });

  it('marks an error reference, and lists a not-upstream warning as a fact line', () => {
    const findings: Record<string, ReferenceFinding[]> = {
      url: [
        { match: '{{nodes.gone.', alias: 'gone', problem: 'not_found', severity: 'error' },
        {
          match: '{{nodes.side.',
          alias: 'side',
          problem: 'not_upstream',
          severity: 'warning',
          step: 'Side',
        },
      ],
    };
    render(
      <Harness
        initial={{ modality: 'image', url: '{{nodes.gone.output.x}}{{nodes.side.output.y}}' }}
        findingsFor={(name) => findings[name] ?? []}
      />
    );
    const box = screen.getByRole('group', { name: 'URL' });
    expect(box).toHaveAttribute('data-status', 'error');
    expect(within(box).getByText('Error')).toBeInTheDocument();
    expect(within(box).getByText('Runs only if Side has finished first')).toBeInTheDocument();
    const input = within(box).getByRole('textbox', { name: 'URL' });
    const status = document.getElementById(input.getAttribute('aria-describedby')!.split(' ')[0]!);
    expect(status).toHaveTextContent('Error: Not found: gone');
  });
});
