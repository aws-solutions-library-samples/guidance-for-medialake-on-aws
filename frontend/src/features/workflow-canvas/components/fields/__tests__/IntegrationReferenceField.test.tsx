/**
 * IntegrationReferenceField — forwards a node field's provider / auth-method
 * constraints to the shared picker, and offers the provider's "get a key" page
 * while nothing is bound.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// The picker is exercised by its own suite; here only what the field hands it
// matters. The rest of the barrel (IntegrationHelpLink, safeHelpUrl) stays real.
const pickerProps = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: (props: Record<string, unknown>) => {
    pickerProps.current = props;
    return <div data-testid="integration-picker" />;
  },
}));

import { IntegrationReferenceField } from '../IntegrationReferenceField';

const HELP_URL = 'https://pro.europeana.eu/pages/get-api';

const baseProps = {
  integrationType: 'pipeline_node',
  provider: 'europeana',
  authMethods: ['api_key'],
  label: 'Europeana API key',
  onChange: vi.fn(),
};

describe('IntegrationReferenceField', () => {
  beforeEach(() => {
    pickerProps.current = {};
  });

  it('passes the field type, provider, auth methods and help URL to the picker', () => {
    render(<IntegrationReferenceField {...baseProps} helpUrl={HELP_URL} value={undefined} />);

    expect(pickerProps.current).toMatchObject({
      type: 'pipeline_node',
      provider: 'europeana',
      authMethods: ['api_key'],
      helpUrl: HELP_URL,
      value: null,
      label: 'Europeana API key',
    });
  });

  it('hands the picker the bare stored integrationId', () => {
    render(<IntegrationReferenceField {...baseProps} value="int-eu" />);
    expect(pickerProps.current.value).toBe('int-eu');
  });

  it('stores the selected integrationId as a bare string', () => {
    const onChange = vi.fn();
    render(<IntegrationReferenceField {...baseProps} onChange={onChange} value={undefined} />);

    (pickerProps.current.onSelect as (id: string) => void)('int-eu');
    expect(onChange).toHaveBeenCalledWith('int-eu');
  });

  it('shows a "get a key" link while nothing is bound', () => {
    render(<IntegrationReferenceField {...baseProps} helpUrl={HELP_URL} value={undefined} />);

    expect(screen.getByText('FORM.INTEGRATION_REFERENCE.HELP_HINT')).toBeInTheDocument();
    const link = screen.getByRole('link', { name: 'HELP_LINK.ARIA_LABEL' });
    expect(link).toHaveAttribute('href', HELP_URL);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
  });

  it('hides the hint once an integration is bound', () => {
    render(<IntegrationReferenceField {...baseProps} helpUrl={HELP_URL} value="int-eu" />);

    expect(screen.queryByText('FORM.INTEGRATION_REFERENCE.HELP_HINT')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('shows no hint without a help URL, or with one that is not https', () => {
    const { rerender } = render(<IntegrationReferenceField {...baseProps} value={undefined} />);
    expect(screen.queryByText('FORM.INTEGRATION_REFERENCE.HELP_HINT')).not.toBeInTheDocument();

    rerender(
      <IntegrationReferenceField
        {...baseProps}
        helpUrl="http://insecure.example/get-key"
        value={undefined}
      />
    );
    expect(screen.queryByText('FORM.INTEGRATION_REFERENCE.HELP_HINT')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('renders the validation error when told to show it', () => {
    render(
      <IntegrationReferenceField
        {...baseProps}
        required
        value={undefined}
        error="Choose an integration for this node."
        showError
      />
    );
    expect(screen.getByText('Choose an integration for this node.')).toBeInTheDocument();
  });
});
