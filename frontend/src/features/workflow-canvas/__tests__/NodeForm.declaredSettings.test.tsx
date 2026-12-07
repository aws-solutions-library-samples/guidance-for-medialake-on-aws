/**
 * The settings form's generic features for declared settings.
 *
 * Connector types declare their settings in the parameter language node manifests use,
 * and both render through NodeForm. What they needed, and every node manifest can use:
 *
 * a. an `api:` option source that carries a sibling (`{integrationId}`): it waits while
 *    the sibling is empty, fetches the resolved URL, and a changed sibling clears the
 *    value chosen from the old list;
 * b. `sets=target:key`: picking an option fills siblings from the picked item;
 * c. a real list control for `array` of text, instead of the JSON editor;
 * d. an optional group left blank is not emitted as an object of empty strings;
 * e. read-only fields (a connector's settings fixed at create).
 *
 * Plus the two a host that hides the footer relies on: live validation, and errors
 * handed in from outside (a server's refusal).
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { NodeFieldDescriptor } from '../api/nodeTypes';

const mockGet = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});

// The picker is exercised by its own suite; here only that it is disabled matters.
const pickerProps = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));
vi.mock('@/shared/components/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/integrations')>()),
  IntegrationPickerField: (props: Record<string, unknown>) => {
    pickerProps.current = props;
    return <div data-testid="integration-picker" />;
  },
}));

import { NodeForm } from '../components/NodeForm';

const fields = (list: Array<Record<string, unknown>>) => list as unknown as NodeFieldDescriptor[];

function renderForm(ui: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

/** The form's most recently emitted values. */
const lastEmitted = (spy: ReturnType<typeof vi.fn>) =>
  spy.mock.calls[spy.mock.calls.length - 1]?.[0] as Record<string, unknown>;

afterEach(() => {
  mockGet.mockReset();
});

// A source listed for the chosen store, which also fills the store's endpoint.
const SOURCE_FIELDS = fields([
  { name: 'storeId', type: 'text', label: 'Store', required: true },
  {
    name: 'sourceId',
    type: 'select',
    label: 'Source',
    required: true,
    dependsOn: 'storeId',
    optionsSource: 'api:/things/sources?storeId={storeId}&fields=id,label&sets=endpoint:endpoint',
  },
  { name: 'endpoint', type: 'text', label: 'Endpoint', required: true },
]);

const SOURCES = {
  data: {
    endpoint: 'https://store.test',
    items: [
      { id: 'src-1', label: 'Main camera', endpoint: 'https://store.test/a' },
      { id: 'src-2', label: 'Wide shot', endpoint: 'https://store.test/b' },
    ],
  },
};

describe('a. an options source that carries a sibling', () => {
  it('waits for the sibling instead of fetching', () => {
    renderForm(
      <NodeForm fields={SOURCE_FIELDS} defaultValues={{}} onSubmit={vi.fn()} hideActions />
    );

    expect(screen.getByText('Select a value in the field above first')).toBeInTheDocument();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it("fetches the URL with the sibling's value encoded, without the form-only hints", async () => {
    mockGet.mockResolvedValue(SOURCES);
    renderForm(
      <NodeForm
        fields={SOURCE_FIELDS}
        defaultValues={{ storeId: 'int/1&x' }}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    await waitFor(() =>
      expect(mockGet).toHaveBeenCalledWith('things/sources?storeId=int%2F1%26x&pageSize=100')
    );
    expect(String(mockGet.mock.calls[0]![0])).not.toMatch(/fields=|sets=/);
  });

  it('fetches again when the sibling changes: the resolved URL is the cache key', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue(SOURCES);
    renderForm(
      <NodeForm
        fields={SOURCE_FIELDS}
        defaultValues={{ storeId: 'a' }}
        onSubmit={vi.fn()}
        hideActions
      />
    );
    await waitFor(() => expect(mockGet).toHaveBeenCalledTimes(1));

    await user.type(screen.getByRole('textbox', { name: /^Store/ }), 'b');

    await waitFor(() =>
      expect(mockGet).toHaveBeenLastCalledWith('things/sources?storeId=ab&pageSize=100')
    );
  });

  it('clears a value chosen from the old list when the sibling changes', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue(SOURCES);
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={SOURCE_FIELDS}
        defaultValues={{ storeId: 'a', sourceId: 'src-1', endpoint: 'https://store.test/a' }}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );
    expect(lastEmitted(onValuesChange)).toMatchObject({ sourceId: 'src-1' });

    await user.type(screen.getByRole('textbox', { name: /^Store/ }), 'x');

    expect(lastEmitted(onValuesChange).sourceId).toBeUndefined();
    expect(lastEmitted(onValuesChange).storeId).toBe('ax');
  });

  it('clears a dependent static select too, not only a multiselect', async () => {
    const user = userEvent.setup();
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={fields([
          { name: 'family', type: 'text', label: 'Family' },
          {
            name: 'member',
            type: 'select',
            label: 'Member',
            dependsOn: 'family',
            options: [
              { value: 'm1', label: 'One' },
              { value: 'm2', label: 'Two' },
            ],
          },
        ])}
        defaultValues={{ family: 'f', member: 'm2' }}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );

    await user.type(screen.getByRole('textbox', { name: 'Family' }), 'g');

    expect(lastEmitted(onValuesChange)).toMatchObject({ family: 'fg', member: undefined });
  });
});

describe('b. sets= fills siblings from the chosen option', () => {
  it('sets each target from the picked item', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue(SOURCES);
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={SOURCE_FIELDS}
        defaultValues={{ storeId: 'a' }}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );

    await user.click(await screen.findByRole('button', { name: /Source/ }));
    await user.click(await screen.findByRole('option', { name: 'Wide shot' }));

    expect(lastEmitted(onValuesChange)).toMatchObject({
      storeId: 'a',
      sourceId: 'src-2',
      endpoint: 'https://store.test/b',
    });
    expect(screen.getByRole('textbox', { name: /^Endpoint/ })).toHaveValue('https://store.test/b');
  });

  it('clears a sibling the newly picked item leaves null', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue({
      data: {
        items: [
          { name: 'eu-bucket', region: 'eu-west-1', accountId: '123456789012' },
          { name: 'media-bucket', region: null, accountId: '123456789012' },
        ],
      },
    });
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={fields([
          {
            name: 'bucket',
            type: 'select',
            label: 'Bucket',
            optionsSource: 'api:/buckets?fields=name,name&sets=region:region,account:accountId',
          },
          { name: 'region', type: 'text', label: 'Region' },
          { name: 'account', type: 'text', label: 'Account' },
        ])}
        defaultValues={{}}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );

    await user.click(await screen.findByRole('button', { name: /Bucket/ }));
    await user.click(await screen.findByRole('option', { name: 'eu-bucket' }));
    expect(lastEmitted(onValuesChange)).toMatchObject({ region: 'eu-west-1' });

    await user.click(await screen.findByRole('button', { name: /Bucket/ }));
    await user.click(await screen.findByRole('option', { name: 'media-bucket' }));

    const values = lastEmitted(onValuesChange);
    expect(values).toMatchObject({ bucket: 'media-bucket', account: '123456789012' });
    // The first bucket's region does not travel with the second.
    expect(values.region).toBeUndefined();
  });

  it('sets the value and its siblings together inside a group', async () => {
    const user = userEvent.setup();
    mockGet.mockResolvedValue(SOURCES);
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={fields([
          {
            name: 'target',
            type: 'group',
            label: 'Target',
            required: true,
            children: SOURCE_FIELDS,
          },
        ])}
        defaultValues={{ target: { storeId: 'a' } }}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );

    await user.click(await screen.findByRole('button', { name: /Source/ }));
    await user.click(await screen.findByRole('option', { name: 'Main camera' }));

    // Two sequential sets would each start from the same stale group object and the
    // second would undo the first.
    expect(lastEmitted(onValuesChange)).toEqual({
      target: { storeId: 'a', sourceId: 'src-1', endpoint: 'https://store.test/a' },
    });
  });
});

describe('c. a list of text', () => {
  const LIST_FIELDS = fields([
    {
      name: 'prefixFilter',
      type: 'group',
      label: 'Key filter',
      children: [
        { name: 'include', type: 'array', items: 'text', label: 'Include', maxItems: 2 },
        { name: 'exclude', type: 'array', items: 'text', label: 'Exclude' },
      ],
    },
  ]);

  it('renders rows of labelled inputs, not the JSON editor', () => {
    renderForm(
      <NodeForm
        fields={LIST_FIELDS}
        defaultValues={{ prefixFilter: { include: ['media/'], exclude: [] } }}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    expect(screen.getByRole('textbox', { name: 'Include 1' })).toHaveValue('media/');
    expect(screen.queryByRole('textbox', { name: 'Exclude 1' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Add an entry to Exclude' })).toBeEnabled();
    expect(screen.queryByText('[')).not.toBeInTheDocument();
  });

  it('emits a string list without blank rows', async () => {
    const user = userEvent.setup();
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={LIST_FIELDS}
        defaultValues={{ prefixFilter: { include: ['media/'], exclude: [] } }}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );

    await user.click(screen.getByRole('button', { name: 'Add an entry to Include' }));
    // A row just added is blank and is not part of the value.
    expect(screen.getByRole('textbox', { name: 'Include 2' })).toHaveValue('');
    expect(lastEmitted(onValuesChange)).toEqual({
      prefixFilter: { include: ['media/'], exclude: [] },
    });

    await user.type(screen.getByRole('textbox', { name: 'Include 2' }), ' raw/ ');
    expect(lastEmitted(onValuesChange)).toEqual({
      prefixFilter: { include: ['media/', 'raw/'], exclude: [] },
    });

    await user.click(screen.getByRole('button', { name: 'Remove Include 1' }));
    expect(lastEmitted(onValuesChange)).toEqual({
      prefixFilter: { include: ['raw/'], exclude: [] },
    });
  });

  it('stops adding at maxItems', async () => {
    const user = userEvent.setup();
    renderForm(
      <NodeForm
        fields={LIST_FIELDS}
        defaultValues={{ prefixFilter: { include: ['a/'], exclude: [] } }}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    const add = screen.getByRole('button', { name: 'Add an entry to Include' });
    await user.click(add);
    expect(add).toBeDisabled();
    expect(screen.getByText('At most 2 entries.')).toBeInTheDocument();
  });

  it('keeps editing other item types as JSON', () => {
    renderForm(
      <NodeForm
        fields={fields([{ name: 'weights', type: 'array', items: 'number', label: 'Weights' }])}
        defaultValues={{ weights: [1, 2] }}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    expect(screen.queryByRole('textbox', { name: 'Weights 1' })).not.toBeInTheDocument();
  });
});

describe('d. an optional group left blank', () => {
  const TAG_FIELDS = fields([
    { name: 'label', type: 'text', label: 'Label' },
    {
      name: 'flowTag',
      type: 'group',
      label: 'Flow tag',
      required: false,
      children: [
        { name: 'key', type: 'text', label: 'Tag', required: true },
        { name: 'value', type: 'text', label: 'Value', required: true },
      ],
    },
  ]);
  const TAG_SCHEMA = {
    type: 'object',
    properties: {
      label: { type: 'string' },
      flowTag: {
        type: 'object',
        properties: {
          key: { type: 'string', minLength: 1 },
          value: { type: 'string', minLength: 1 },
        },
        required: ['key', 'value'],
      },
    },
  };

  it('is not emitted as an object of empty strings', async () => {
    const user = userEvent.setup();
    const onValuesChange = vi.fn();
    renderForm(
      <NodeForm
        fields={TAG_FIELDS}
        configSchema={TAG_SCHEMA}
        defaultValues={{}}
        onSubmit={vi.fn()}
        onValuesChange={onValuesChange}
        hideActions
      />
    );
    const tag = screen.getByRole('textbox', { name: /^Tag/ });

    await user.type(tag, 'role');
    expect(lastEmitted(onValuesChange)).toEqual({ flowTag: { key: 'role' } });

    await user.clear(tag);
    expect(lastEmitted(onValuesChange)).toEqual({});
  });

  it('is left out of a submit, which then validates', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    renderForm(
      <NodeForm
        fields={TAG_FIELDS}
        configSchema={TAG_SCHEMA}
        defaultValues={{ label: 'x', flowTag: { key: '', value: '' } }}
        onSubmit={onSubmit}
      />
    );

    await user.click(screen.getByRole('button', { name: /submit/i }));

    expect(onSubmit).toHaveBeenCalledWith({ label: 'x' });
  });

  it('is still emitted, and refused, when half filled', async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    renderForm(
      <NodeForm
        fields={TAG_FIELDS}
        configSchema={TAG_SCHEMA}
        defaultValues={{ flowTag: { key: 'role', value: '' } }}
        onSubmit={onSubmit}
      />
    );

    await user.click(screen.getByRole('button', { name: /submit/i }));

    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe('e. read-only fields', () => {
  it('shows them through each control’s disabled state', () => {
    renderForm(
      <NodeForm
        fields={fields([
          { name: 'bucket', type: 'text', label: 'Bucket' },
          {
            name: 'uploads',
            type: 'select',
            label: 'Uploads',
            options: [
              { value: 'read_only', label: 'Read only' },
              { value: 'read_write', label: 'Read and write' },
            ],
          },
          { name: 'store', type: 'integration_reference', label: 'Store', provider: 'example' },
          { name: 'concurrency', type: 'number', label: 'Concurrency' },
        ])}
        defaultValues={{ bucket: 'media', uploads: 'read_only', store: 'int-1', concurrency: 4 }}
        readOnlyFields={['bucket', 'uploads', 'store']}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    expect(screen.getByRole('textbox', { name: 'Bucket' })).toBeDisabled();
    expect(screen.getByRole('textbox', { name: 'Bucket' })).toHaveValue('media');
    expect(screen.getByRole('button', { name: /Uploads/ })).toBeDisabled();
    expect(pickerProps.current).toMatchObject({ value: 'int-1', isDisabled: true });
    expect(screen.getByRole('spinbutton', { name: 'Concurrency' })).toBeEnabled();
  });

  it('disables an API-sourced select and every child of a read-only group', async () => {
    mockGet.mockResolvedValue(SOURCES);
    renderForm(
      <NodeForm
        fields={fields([
          {
            name: 'target',
            type: 'group',
            label: 'Target',
            children: SOURCE_FIELDS,
          },
        ])}
        defaultValues={{ target: { storeId: 'a', sourceId: 'src-1', endpoint: 'https://e' } }}
        readOnlyFields={['target']}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    const group = screen.getByRole('group', { name: /Target/ });
    expect(within(group).getByRole('textbox', { name: /^Store/ })).toBeDisabled();
    expect(await within(group).findByRole('button', { name: /Source/ })).toBeDisabled();
  });
});

describe('live validation and errors from outside', () => {
  const NUMBER_FIELDS = fields([
    { name: 'interval', type: 'number', label: 'Interval', integer: true, min: 1, max: 50 },
    { name: 'endpoint', type: 'text', label: 'Endpoint', required: true },
  ]);
  const NUMBER_SCHEMA = {
    type: 'object',
    properties: {
      interval: { type: 'integer', minimum: 1, maximum: 50 },
      endpoint: { type: 'string', pattern: '^https://' },
    },
    required: ['endpoint'],
  };

  it('marks a touched field as it goes wrong and clears it when fixed', async () => {
    const user = userEvent.setup();
    renderForm(
      <NodeForm
        fields={NUMBER_FIELDS}
        configSchema={NUMBER_SCHEMA}
        defaultValues={{ interval: 10, endpoint: 'https://e' }}
        onSubmit={vi.fn()}
        hideActions
        validateOnChange
      />
    );
    const interval = screen.getByRole('spinbutton', { name: 'Interval' });

    await user.clear(interval);
    await user.type(interval, '51');
    expect(interval).toHaveAccessibleDescription(/50/);

    await user.clear(interval);
    await user.type(interval, '50');
    expect(interval).not.toHaveAccessibleDescription(/50/);
  });

  it('reads an emptied required field as required, not as a type error', async () => {
    const user = userEvent.setup();
    renderForm(
      <NodeForm
        fields={NUMBER_FIELDS}
        configSchema={NUMBER_SCHEMA}
        defaultValues={{ endpoint: 'https://e' }}
        onSubmit={vi.fn()}
        hideActions
        validateOnChange
      />
    );

    await user.clear(screen.getByRole('textbox', { name: /^Endpoint/ }));

    expect(screen.getByText('This field is required.')).toBeInTheDocument();
  });

  it('says what to change in words, not in Zod’s developer messages', async () => {
    // Production bundles carry no Zod English locale: every problem read "Invalid input".
    const user = userEvent.setup();
    renderForm(
      <NodeForm
        fields={NUMBER_FIELDS}
        configSchema={NUMBER_SCHEMA}
        defaultValues={{ interval: 10, endpoint: 'https://e' }}
        onSubmit={vi.fn()}
        hideActions
        validateOnChange
      />
    );
    const interval = screen.getByRole('spinbutton', { name: 'Interval' });
    const endpoint = screen.getByRole('textbox', { name: /^Endpoint/ });

    await user.clear(interval);
    await user.type(interval, '0');
    expect(interval).toHaveAccessibleDescription('At least 1.');

    await user.clear(interval);
    await user.type(interval, '51');
    expect(interval).toHaveAccessibleDescription('At most 50.');

    await user.clear(endpoint);
    await user.type(endpoint, 'http://e');
    expect(endpoint).toHaveAccessibleDescription('Not in the expected format.');
  });

  it('shows an error handed in beside its field, touched or not, nested too', () => {
    renderForm(
      <NodeForm
        fields={[
          ...NUMBER_FIELDS,
          ...fields([
            {
              name: 'filter',
              type: 'group',
              label: 'Filter',
              children: [{ name: 'include', type: 'array', items: 'text', label: 'Include' }],
            },
          ]),
        ]}
        defaultValues={{ endpoint: 'https://e' }}
        errors={{
          endpoint: 'must be the integration endpoint',
          'filter.include': 'too many patterns',
        }}
        onSubmit={vi.fn()}
        hideActions
      />
    );

    expect(screen.getByRole('textbox', { name: /^Endpoint/ })).toHaveAccessibleDescription(
      /must be the integration endpoint/
    );
    expect(screen.getByText('too many patterns')).toBeInTheDocument();
  });
});
