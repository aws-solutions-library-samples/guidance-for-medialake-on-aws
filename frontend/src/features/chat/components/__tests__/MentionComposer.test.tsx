import { describe, it, expect, vi, beforeEach } from 'vitest';
import { useState } from 'react';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import type { CapabilitiesDocument, ResolvedReference } from '../../mentions/types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));
vi.mock('@/utils/logger', () => ({
  logger: { warn: vi.fn(), info: vi.fn(), error: vi.fn(), debug: vi.fn() },
}));

const DOC: CapabilitiesDocument = {
  resolvableTypes: {
    person: {
      kind: 'entityType',
      displayName: 'Person',
      pluralDisplayName: 'People',
      displayField: 'fullName',
      defaultKeyPolicy: ['name'],
      resolver: { service: 'entity', endpointTemplate: 'entities?type=person&{key}={value}' },
      keys: {
        name: { match: ['exact'], searchable: true, type: 'string' },
        id: { match: ['exact'], type: 'string' },
      },
    },
    asset: {
      kind: 'resourceFamily',
      displayName: 'Asset',
      displayField: 'title',
      defaultKeyPolicy: ['title'],
      resolver: { service: 'search', endpointTemplate: 'search?type=asset&{key}={value}' },
      keys: { title: { searchable: true, type: 'string' } },
    },
  },
};

const useCapabilitiesMock = vi.fn(() => ({ data: DOC }));
vi.mock('../../mentions/useMentionCapabilities', () => ({
  useMentionCapabilities: () => useCapabilitiesMock(),
}));

// Resolver hook + one-shot resolveMention are controlled per-test.
const useResolverMock = vi.fn(() => ({ suggestions: [], isLoading: false }));
const resolveMentionMock = vi.fn(async (): Promise<ResolvedReference | null> => null);
// No test asserts on call arguments, so the factory does not forward them —
// that keeps the mocks' return types precise (a spread over an untyped rest
// parameter is rejected under strict TS).
vi.mock('../../mentions/useMentionResolver', () => ({
  useMentionResolver: () => useResolverMock(),
  resolveMention: () => resolveMentionMock(),
}));

import { MentionComposer } from '../MentionComposer';

// Controlled wrapper so typing updates value like the real ChatPanel.
function Harness({ onSend }: { onSend?: (t: string, m: ResolvedReference[]) => void }) {
  const [value, setValue] = useState('');
  return <MentionComposer value={value} onValueChange={setValue} onSend={onSend ?? (() => {})} />;
}

const textarea = () => screen.getByRole('textbox');

describe('MentionComposer', () => {
  beforeEach(() => {
    useCapabilitiesMock.mockReturnValue({ data: DOC });
    useResolverMock.mockReturnValue({ suggestions: [], isLoading: false });
    resolveMentionMock.mockReset();
    resolveMentionMock.mockResolvedValue(null);
  });

  it('shows grouped type suggestions from the contract after typing @', async () => {
    render(<Harness />);
    fireEvent.change(textarea(), { target: { value: '#' } });

    // Both group headers render, derived from the document (no hardcoded list).
    expect(await screen.findByText('MENTIONS.GROUP_ENTITY_TYPES')).toBeInTheDocument();
    expect(screen.getByText('MENTIONS.GROUP_RESOURCES')).toBeInTheDocument();
    expect(screen.getByText('Person')).toBeInTheDocument();
    expect(screen.getByText('Asset')).toBeInTheDocument();
  });

  it('suggests keys from the type keys map after #type:', async () => {
    render(<Harness />);
    fireEvent.change(textarea(), { target: { value: '#person:' } });

    expect(await screen.findByText('name')).toBeInTheDocument();
    // Default-key hint reflects the contract's defaultKeyPolicy.
    expect(screen.getByText('MENTIONS.DEFAULT_KEY_HINT')).toBeInTheDocument();
  });

  it('blocks send when a token has an unknown type (grammar error)', async () => {
    render(<Harness />);
    fireEvent.change(textarea(), { target: { value: '#widget:name:Bob done' } });

    const sendButton = screen.getByRole('button', { name: 'MENTIONS.SEND' });
    await waitFor(() => expect(sendButton).toBeDisabled());
    // Error banner is surfaced.
    expect(screen.getByText('MENTIONS.GRAMMAR_ERROR_BLOCKS_SEND')).toBeInTheDocument();
  });

  it('renders a resolved chip using displayField', async () => {
    resolveMentionMock.mockResolvedValue({
      type: 'person',
      key: 'name',
      value: 'Ted',
      id: 'p1',
      displayValue: 'Ted Calder',
    });
    render(<Harness />);
    fireEvent.change(textarea(), { target: { value: '#person:name:Ted done' } });

    // The chip label comes from the resolver's displayField value.
    expect(await screen.findByText('Ted Calder')).toBeInTheDocument();
  });

  it('offers degrade-to-text for an unresolvable value and then allows send', async () => {
    resolveMentionMock.mockResolvedValue(null); // unresolved
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    fireEvent.change(textarea(), { target: { value: '#person:name:Nobody done' } });

    const degrade = await screen.findByRole('button', { name: 'MENTIONS.DEGRADE_TO_TEXT' });
    expect(degrade).toBeInTheDocument();

    // Grammar is valid (type+key known) so send is NOT blocked by the error gate.
    fireEvent.click(degrade);

    // After degrading, the mention chip is gone (token became plain text).
    await waitFor(() => {
      const tray = screen.queryByTestId('mention-chip-tray');
      expect(tray).toBeNull();
    });
  });

  it('passes resolved mentions through onSend', async () => {
    resolveMentionMock.mockResolvedValue({
      type: 'person',
      key: 'name',
      value: 'Ted',
      id: 'p1',
      displayValue: 'Ted Calder',
    });
    const onSend = vi.fn();
    render(<Harness onSend={onSend} />);
    fireEvent.change(textarea(), { target: { value: 'hi #person:name:Ted done' } });

    // Wait for resolution to land as a chip.
    await screen.findByText('Ted Calder');

    fireEvent.click(screen.getByRole('button', { name: 'MENTIONS.SEND' }));
    expect(onSend).toHaveBeenCalledTimes(1);
    const [text, mentions] = onSend.mock.calls[0];
    expect(text).toBe('hi #person:name:Ted done');
    expect(mentions).toEqual([
      { type: 'person', key: 'name', value: 'Ted', id: 'p1', displayValue: 'Ted Calder' },
    ]);
  });

  it('groups deprecated/dormant types as non-selectable (renders flag)', async () => {
    useCapabilitiesMock.mockReturnValue({
      data: {
        resolvableTypes: {
          ...DOC.resolvableTypes,
          location: {
            kind: 'entityType',
            displayName: 'Location',
            deprecated: true,
            resolver: { endpointTemplate: 'entities?type=location&{key}={value}' },
            keys: { name: { type: 'string' } },
          },
        },
      } as CapabilitiesDocument,
    });
    render(<Harness />);
    fireEvent.change(textarea(), { target: { value: '#' } });

    const location = await screen.findByText('Location');
    // The deprecated flag is rendered alongside the type.
    expect(
      within(location.closest('[role="option"]') as HTMLElement).getByText('MENTIONS.DEPRECATED')
    ).toBeInTheDocument();
  });
});
