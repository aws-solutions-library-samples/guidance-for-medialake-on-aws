import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { PromptSlotsField } from '../PromptSlotsField';

const validate = vi.fn();

vi.mock('@/features/prompts/api', () => ({
  useValidateBindings: (...args: unknown[]) => validate(...args),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts && Object.keys(opts).length ? `${key}:${JSON.stringify(opts)}` : key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
  }),
}));

const declaration = {
  promptId: '01ABC',
  slug: 'product-shot-description',
  version: '2.0.0',
  range: '^2',
  resolvedAgainst: 'version',
  valid: false,
  variables: [
    { name: 'asset_name', type: 'text', required: true, description: 'Filename' },
    { name: 'instructions', type: 'text', required: false, default: '' },
    { name: 'image_url', type: 'image', required: true, purpose: 'source' },
  ],
  unknownVariables: ['typo'],
  missingRequiredVariables: ['asset_name'],
};

const baseProps = {
  label: 'Prompt Slots',
  onChange: () => {},
  error: undefined,
  showError: false,
};

describe('PromptSlotsField', () => {
  beforeEach(() => {
    validate.mockReset();
  });

  it('asks the author to pick a prompt when none is bound, and does not query', () => {
    validate.mockReturnValue({ data: undefined, isLoading: false, isError: false });
    render(<PromptSlotsField {...baseProps} value={{}} allValues={{}} />);
    expect(screen.getByText('FORM.PROMPT_SLOTS_PICK_PROMPT')).toBeInTheDocument();
    // enabled: false → the hook is still called (React rules) but with no ref.
    expect(validate.mock.calls[0][0]).toBeUndefined();
  });

  it('renders one row per declared slot, marks the node-supplied one, and flags unknown keys', () => {
    validate.mockReturnValue({ data: declaration, isLoading: false, isError: false });
    render(
      <PromptSlotsField
        {...baseProps}
        value={{ typo: '{{x}}' }}
        allValues={{
          prompt: { promptId: 'product-shot-description', range: '^2' },
          model: { aliasId: 'default-vision' },
        }}
        suppliedVariables={['image_url']}
      />
    );
    // Queried by slug + range, with the current keys PLUS the node-supplied
    // variable, and the node's model so the fit is checked.
    expect(validate).toHaveBeenCalledWith(
      'product-shot-description',
      expect.arrayContaining(['typo', 'image_url']),
      { range: '^2' },
      { alias: 'default-vision' }
    );
    expect(screen.getByText('asset_name')).toBeInTheDocument();
    expect(screen.getByText('instructions')).toBeInTheDocument();
    expect(screen.getByText('FORM.PROMPT_SLOTS_SUPPLIED_BY_NODE')).toBeInTheDocument();
    // The supplied slot has no input of its own; the others do.
    expect(screen.queryByLabelText('image_url')).toBeNull();
    expect(screen.getByLabelText('asset_name')).toBeInTheDocument();
    // Unknown key is shown as an error with a remove action.
    expect(screen.getByText('typo')).toBeInTheDocument();
    expect(screen.getByText('FORM.PROMPT_SLOTS_UNKNOWN')).toBeInTheDocument();
  });

  it('commits a slot value under the declared name and removes unknown keys', () => {
    validate.mockReturnValue({ data: declaration, isLoading: false, isError: false });
    const onChange = vi.fn();
    render(
      <PromptSlotsField
        {...baseProps}
        onChange={onChange}
        value={{ typo: '{{x}}' }}
        allValues={{ prompt: { promptId: '01ABC' } }}
      />
    );
    fireEvent.change(screen.getByLabelText('asset_name'), {
      target: { value: '{{nodes.trigger.output.key}}' },
    });
    expect(onChange).toHaveBeenLastCalledWith({
      typo: '{{x}}',
      asset_name: '{{nodes.trigger.output.key}}',
    });
    fireEvent.click(screen.getByLabelText('FORM.PROMPT_SLOTS_REMOVE:{"name":"typo"}'));
    expect(onChange).toHaveBeenLastCalledWith({});
  });

  it('says so when the prompt has no published version and the draft stood in', () => {
    validate.mockReturnValue({
      data: { ...declaration, resolvedAgainst: 'draft', version: null },
      isLoading: false,
      isError: false,
    });
    render(
      <PromptSlotsField {...baseProps} value={{}} allValues={{ prompt: { promptId: 'x' } }} />
    );
    expect(screen.getByText('FORM.PROMPT_SLOTS_DRAFT')).toBeInTheDocument();
  });

  it('reports when the declaration cannot be loaded', () => {
    validate.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    render(
      <PromptSlotsField {...baseProps} value={{}} allValues={{ prompt: { promptId: 'x' } }} />
    );
    expect(screen.getByText('FORM.PROMPT_SLOTS_UNAVAILABLE')).toBeInTheDocument();
  });
});
