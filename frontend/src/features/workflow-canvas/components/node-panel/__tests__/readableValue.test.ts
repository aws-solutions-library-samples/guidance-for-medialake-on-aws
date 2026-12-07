/** Group summaries name references and API-loaded ids the way a person reads them. */
import { describe, expect, it } from 'vitest';
import type { NodeFieldDescriptor } from '../../../api/nodeTypes';
import { readableValue } from '../panelText';

const t = (key: string) => key;
const text = { name: 'asset', type: 'text', label: 'Asset' } as NodeFieldDescriptor;
const connectors = {
  name: 'connectors',
  type: 'multiselect',
  label: 'Connectors',
  optionsSource: 'api:/nodes/field-options?source=connectors',
} as unknown as NodeFieldDescriptor;

describe('readableValue', () => {
  it('reads a reference as Step › field', () => {
    const stepLabel = (alias: string) =>
      alias === 'subtitle_parse' ? 'Parse & Validate' : undefined;
    expect(readableValue(text, '{{nodes.subtitle_parse.output.asset_id}}', t, { stepLabel })).toBe(
      'Parse & Validate › asset_id'
    );
    expect(readableValue(text, 'id: {{nodes.gone.output.x}}', t, { stepLabel })).toBe(
      'id: gone › x'
    );
  });

  it('names an API-loaded id, and falls back to it while the list loads', () => {
    const optionLabels = new Map([['8c86a4c3', 'Media Lake intake']]);
    expect(readableValue(connectors, ['8c86a4c3'], t, { optionLabels })).toBe('Media Lake intake');
    expect(readableValue(connectors, ['8c86a4c3'], t, { optionLabels: new Map() })).toBe(
      '8c86a4c3'
    );
  });
});
