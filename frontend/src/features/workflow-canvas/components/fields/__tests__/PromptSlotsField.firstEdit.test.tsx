/**
 * Filling an empty slot keeps the whole value.
 *
 * The slot names are part of the bindings query key, so the first character typed into
 * an empty slot map adds a key and starts a new validation request. The form must keep
 * showing the declaration (and the same input element) while that request runs;
 * otherwise the row unmounts, a fresh input mounts when the answer arrives, and only the
 * first character survives. This test runs the real `useValidateBindings` hook against a
 * stub API whose answers are held until the test releases them.
 */

import { useState } from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { PromptSlotsField } from '../PromptSlotsField';

const pending: Array<() => void> = [];
const post = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, post: (...args: unknown[]) => post(...args) } };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));

function declarationFor(slotNames: string[]) {
  return {
    promptId: '01ABC',
    slug: 'summarize-transcript',
    version: 1,
    alias: 'latest',
    resolvedAgainst: 'version',
    valid: slotNames.includes('text') && slotNames.includes('asset_id'),
    slots: [
      { name: 'text', type: 'string', required: true },
      { name: 'asset_id', type: 'string', required: true },
    ],
    unknownSlots: [],
    missingRequiredSlots: ['text', 'asset_id'].filter((n) => !slotNames.includes(n)),
  };
}

function Harness() {
  const [slots, setSlots] = useState<unknown>({});
  return (
    <PromptSlotsField
      label="Prompt Slots"
      value={slots}
      onChange={setSlots}
      allValues={{ prompt: { promptId: 'summarize-transcript', alias: 'latest' }, slots }}
    />
  );
}

function renderHarness() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Harness />
    </QueryClientProvider>
  );
}

async function releaseAll() {
  await act(async () => {
    while (pending.length) pending.shift()!();
  });
}

describe('PromptSlotsField first edit', () => {
  beforeEach(() => {
    pending.length = 0;
    post.mockReset();
    // Each validation answers only when the test releases it, like a real round trip.
    post.mockImplementation(
      (_url: string, body: { slotNames: string[] }) =>
        new Promise((resolve) => {
          pending.push(() => resolve({ data: declarationFor(body.slotNames) }));
        })
    );
  });

  it('keeps every character typed into an empty slot, in the same input', async () => {
    renderHarness();
    await releaseAll();
    const input = await screen.findByLabelText('text');

    const user = userEvent.setup();
    await user.click(input);
    await user.type(input, '{{{{nodes.transcribe.output.text}}');
    // The first keystroke changed the slot names and started a new validation;
    // answering it must not swap the input out from under the author.
    await releaseAll();

    const after = screen.getByLabelText('text');
    expect(after).toBe(input);
    expect(after).toHaveValue('{{nodes.transcribe.output.text}}');
    expect(after).toHaveFocus();
    await waitFor(() =>
      expect(post).toHaveBeenLastCalledWith(
        'prompts/summarize-transcript/bindings/validate',
        expect.objectContaining({ slotNames: ['text'] })
      )
    );
  });

  it('keeps the row mounted while the new validation is still in flight', async () => {
    renderHarness();
    await releaseAll();
    const input = await screen.findByLabelText('asset_id');

    const user = userEvent.setup();
    await user.type(input, 'abc');

    // Not released yet: the previous declaration stands in, so the row is still there.
    expect(pending.length).toBeGreaterThan(0);
    expect(screen.getByLabelText('asset_id')).toBe(input);
    expect(input).toHaveValue('abc');
  });
});
