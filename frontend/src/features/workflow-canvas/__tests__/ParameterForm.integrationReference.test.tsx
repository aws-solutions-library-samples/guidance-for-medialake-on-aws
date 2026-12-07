/**
 * A required `integration_reference` field left unbound fails the node form.
 *
 * The deploy refuses it (INTEGRATION_NOT_CONFIGURED) from the field descriptor's
 * `required` flag, whether or not the manifest's config schema lists the field —
 * resolve-person-portrait's schema lists none of its five, tmdb-lookup's lists
 * its one. Either way the author is told in words at authoring time, like any
 * other invalid field, instead of by a failed deploy.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ParameterFormHarness as NodeForm } from '../components/node-panel/__tests__/parameterFormHarness';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

// The real picker renders; only its data source is replaced.
vi.mock('@/features/integrations/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/features/integrations/api')>()),
  useIntegrations: () => ({
    data: [
      {
        integrationId: 'int-eu',
        name: 'europeana-key',
        displayName: 'Europeana key',
        provider: 'europeana',
        authMethod: 'api_key',
        health: { status: 'healthy' },
      },
    ],
    isLoading: false,
  }),
  useCreateIntegration: () => ({ mutate: vi.fn(), isPending: false }),
}));

const REQUIRED_MESSAGE = 'Choose an integration for this node.';

const integrationField = (over: Record<string, unknown> = {}): NodeFieldDescriptor =>
  ({
    name: 'europeanaIntegration',
    type: 'integration_reference',
    label: 'Europeana API key',
    required: true,
    supportsVariables: false,
    integrationType: 'pipeline_node',
    provider: 'europeana',
    authMethods: ['api_key'],
    hosts: ['api.europeana.eu'],
    helpUrl: 'https://pro.europeana.eu/pages/get-api',
    ...over,
  }) as unknown as NodeFieldDescriptor;

function renderForm(
  fields: NodeFieldDescriptor[],
  defaults: Record<string, unknown> = {},
  configSchema: Record<string, unknown> = {}
) {
  const onSubmit = vi.fn();
  render(
    <NodeForm
      fields={fields}
      configSchema={configSchema}
      defaultValues={defaults}
      onSubmit={onSubmit}
    />
  );
  return { onSubmit };
}

describe('ParameterForm required integration_reference', () => {
  it('blocks submit with a clear message when a required integration is unbound', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([integrationField()]);

    await user.click(screen.getByRole('button', { name: /submit/i }));

    expect(await screen.findByText(REQUIRED_MESSAGE)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('says so in words even when the config schema already requires the field', async () => {
    // tmdb-lookup's shape: the schema lists the field with minLength 1, which on
    // its own surfaces Zod's generic "expected string" message.
    const user = userEvent.setup();
    const { onSubmit } = renderForm(
      [integrationField()],
      {},
      {
        type: 'object',
        properties: { europeanaIntegration: { type: 'string', minLength: 1 } },
        required: ['europeanaIntegration'],
      }
    );

    await user.click(screen.getByRole('button', { name: /submit/i }));

    expect(await screen.findByText(REQUIRED_MESSAGE)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('treats a blank string as unbound', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([integrationField()], { europeanaIntegration: '   ' });

    await user.click(screen.getByRole('button', { name: /submit/i }));

    expect(await screen.findByText(REQUIRED_MESSAGE)).toBeInTheDocument();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('submits a bound integration as the bare integrationId', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([integrationField()], { europeanaIntegration: 'int-eu' });

    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0]).toEqual({ europeanaIntegration: 'int-eu' });
    expect(screen.queryByText(REQUIRED_MESSAGE)).not.toBeInTheDocument();
  });

  it('stores the integration picked in the form as a bare string', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([integrationField()]);

    await user.click(screen.getByRole('button', { name: 'Europeana API key' }));
    await user.click(screen.getByText('Europeana key'));
    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(onSubmit.mock.calls[0]![0]).toEqual({ europeanaIntegration: 'int-eu' });
  });

  it('lets an optional integration stay unbound', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm([integrationField({ required: false })]);

    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
    expect(screen.queryByText(REQUIRED_MESSAGE)).not.toBeInTheDocument();
  });

  it('does not require a field that is hidden by its visibility rule', async () => {
    const user = userEvent.setup();
    const { onSubmit } = renderForm(
      [integrationField({ visibleWhen: { field: 'source', equals: 'europeana' } })],
      { source: 'flickr' }
    );

    await user.click(screen.getByRole('button', { name: /submit/i }));

    await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  });
});
