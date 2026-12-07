import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { PromptReferenceField } from '../PromptReferenceField';

const prompts = [
  {
    promptId: '01M2PDPQN0G2WPYNH8MNBQ3VQJ',
    name: 'Image Topic Summary',
    slug: 'image-topic-summary',
    aliases: { latest: 1 },
    status: 'active',
  },
];

vi.mock('@/features/prompts/api', () => ({
  usePrompts: () => ({ data: prompts, isLoading: false, isError: false }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));

const baseProps = { label: 'Prompt', onChange: () => {}, error: undefined, showError: false };

describe('PromptReferenceField', () => {
  it('resolves a value bound by SLUG, as the shipped templates bind it', () => {
    // `{"promptId": "image-topic-summary"}` is what a template writes and what the
    // Prompt Service resolves at compile. Matching only the ULID left the picker
    // blank, so an author could not see which prompt a hydrated node was bound to.
    render(
      <PromptReferenceField
        {...baseProps}
        value={{ promptId: 'image-topic-summary', alias: 'latest' }}
      />
    );
    expect(screen.getAllByText('Image Topic Summary').length).toBeGreaterThan(0);
  });

  it('still resolves a value bound by prompt id', () => {
    render(
      <PromptReferenceField
        {...baseProps}
        value={{ promptId: '01M2PDPQN0G2WPYNH8MNBQ3VQJ', alias: 'latest' }}
      />
    );
    expect(screen.getAllByText('Image Topic Summary').length).toBeGreaterThan(0);
  });

  it('does not rewrite the stored value just because the field rendered', () => {
    const onChange = vi.fn();
    render(
      <PromptReferenceField
        {...baseProps}
        onChange={onChange}
        value={{ promptId: 'image-topic-summary', alias: 'latest' }}
      />
    );
    expect(onChange).not.toHaveBeenCalled();
  });
});
