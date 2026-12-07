import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { NodeForm } from '../NodeForm';
import type { NodeFieldDescriptor } from '../../api/nodeTypes';

// A connector declaration's select options are i18n keys (the TAMS connector's
// "How new media is found" showed `CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.POLL` raw).
const keyed = [
  {
    name: 'ingestMode',
    type: 'select',
    label: 'CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.LABEL',
    required: false,
    options: [
      { value: 'poll', label: 'CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.POLL' },
      { value: 'webhook', label: 'CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.WEBHOOK' },
    ],
  },
] as unknown as NodeFieldDescriptor[];

const single = [
  {
    name: 'mode',
    type: 'select',
    label: 'Mode',
    required: false,
    options: [{ value: 'poll', label: 'CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.POLL' }],
  },
] as unknown as NodeFieldDescriptor[];

describe('NodeForm select option labels', () => {
  it('translates key-shaped option labels instead of showing the key', () => {
    render(<NodeForm fields={keyed} defaultValues={{ ingestMode: 'poll' }} onSubmit={() => {}} />);
    expect(screen.queryAllByText('CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.POLL')).toHaveLength(0);
  });

  it('translates the label of a single-option select', () => {
    render(<NodeForm fields={single} defaultValues={{ mode: 'poll' }} onSubmit={() => {}} />);
    expect(screen.queryByText('CONNECTOR_PARAMETERS.TAMS.INGEST_MODE.POLL')).toBeNull();
  });
});
