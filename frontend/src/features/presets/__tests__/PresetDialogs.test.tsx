/**
 * The four preset authoring dialogs.
 *
 * Each of these pins a payload the dialog previously got wrong or could not send at
 * all. They are grouped in one file because they share the same mocks — the point of
 * each test is the request body, not the chrome.
 *
 * - **Create** did not exist; a preset could only be born on the canvas.
 * - **Edit** offered a "Reload" on a 409 that only CLOSED the dialog, so the next
 *   open re-rendered the same stale revision from cache and conflicted again.
 * - **Publish** sent only `version` + `configuration`, so a published (immutable)
 *   version silently inherited the pointer's range/target/partial.
 * - **Copy** POSTed an empty body, so every copy was named after its source and was
 *   indistinguishable from it in the list the user looks at next.
 */
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { NodePreset } from '@/features/workflow-canvas/api/presetTypes';

const mockT = (key: string, options?: Record<string, unknown>) =>
  key
    .replace(/^.*?:/, '')
    .replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

const { toastError, toastSuccess } = vi.hoisted(() => ({
  toastError: vi.fn(),
  toastSuccess: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { error: toastError, success: toastSuccess, info: vi.fn() } };
});

vi.mock('@/features/workflow-canvas/api/nodeHooks', () => ({
  useNodes: () => ({
    data: [
      { nodeId: 'mediaconvert-submit', title: 'MediaConvert' },
      { nodeId: 'ffmpeg', title: 'FFmpeg' },
    ],
  }),
  useNodeVersions: () => ({
    data: [
      { nodeId: 'mediaconvert-submit', version: '2.2.0' },
      { nodeId: 'mediaconvert-submit', version: '2.0.0' },
    ],
  }),
  useNodeVersion: () => ({ data: undefined, isLoading: false, isError: true }),
}));

// The configuration editor has its own suite; here it stands in so the dialogs'
// payloads are what is under test.
const configEditorProps = vi.fn();
vi.mock('../PresetConfigEditor', () => ({
  PresetConfigEditor: (props: {
    nodeId: string;
    targetNodeVersion: string;
    value: Record<string, unknown>;
    onChange: (v: Record<string, unknown>) => void;
    onValidityChange?: (v: boolean) => void;
  }) => {
    configEditorProps(props);
    return (
      <div>
        <button type="button" onClick={() => props.onChange({ codec: 'HEVC' })}>
          set-config
        </button>
        <button type="button" onClick={() => props.onValidityChange?.(false)}>
          break-config
        </button>
      </div>
    );
  },
}));

const createAsync = vi.fn();
const updateAsync = vi.fn();
const publishAsync = vi.fn();
const copyAsync = vi.fn();
const presetQuery = vi.fn();
vi.mock('@/features/workflow-canvas/api/presetHooks', () => ({
  useCreatePreset: () => ({ mutateAsync: createAsync, isPending: false }),
  useUpdatePreset: () => ({ mutateAsync: updateAsync, isPending: false }),
  usePublishPresetVersion: () => ({ mutateAsync: publishAsync, isPending: false }),
  useCopyPresetToTenant: () => ({ mutateAsync: copyAsync, isPending: false }),
  usePreset: (nodeId: string, presetId: string) => presetQuery(nodeId, presetId),
}));

import { ApiError } from '@/shared/api';
import { PresetCreateDialog } from '../PresetCreateDialog';
import { PresetEditDialog } from '../PresetEditDialog';
import { PresetPublishDialog } from '../PresetPublishDialog';
import { PresetCopyDialog } from '../PresetCopyDialog';
import { PresetSunsetDialog } from '../PresetSunsetDialog';

function preset(over: Partial<NodePreset> = {}): NodePreset {
  return {
    presetId: 'web-proxy',
    nodeId: 'mediaconvert-submit',
    nodeVersionRange: '^2.0.0',
    targetNodeVersion: '2.2.0',
    name: 'Web proxy 720p',
    description: 'H.264 720p proxy',
    icon: 'film',
    origin: 'tenant',
    ownerTenantId: 't-1',
    tags: ['proxy'],
    partial: false,
    configuration: { codec: 'H_264' },
    revision: 4,
    latestVersion: null,
    copiedFrom: null,
    deprecated: false,
    createdBy: 'user-1',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-02-01T00:00:00Z',
    ...over,
  };
}

/** An ApiError built the way the client actually produces one (see errors.ts). */
function apiError(status: number, message = 'boom', details?: unknown) {
  return new ApiError({
    status,
    error: {
      message,
      code: 'TEST_ERROR',
      correlationId: 'test',
      timestamp: '2026-01-01T00:00:00Z',
      details,
    },
  } as never);
}

/** Pick a value from a RAC Select by its visible option text. */
async function pickOption(
  user: ReturnType<typeof userEvent.setup>,
  triggerName: string | RegExp,
  optionText: string
) {
  await user.click(screen.getByRole('button', { name: triggerName }));
  await user.click(await screen.findByRole('option', { name: optionText }));
}

beforeEach(() => {
  vi.clearAllMocks();
  createAsync.mockResolvedValue(preset({ presetId: 'new-preset', name: 'New' }));
  updateAsync.mockResolvedValue(preset());
  publishAsync.mockResolvedValue({ version: '1.1.0' });
  copyAsync.mockResolvedValue(preset({ presetId: 'copy' }));
  presetQuery.mockReturnValue({ data: undefined, isFetching: false, refetch: vi.fn() });
});

// ---------------------------------------------------------------------------
// Create
// ---------------------------------------------------------------------------

describe('PresetCreateDialog', () => {
  function renderCreate(props: Partial<React.ComponentProps<typeof PresetCreateDialog>> = {}) {
    return render(
      <PresetCreateDialog isOpen onClose={vi.fn()} initialNodeId="mediaconvert-submit" {...props} />
    );
  }

  it('cannot submit before a node and version are chosen', () => {
    render(<PresetCreateDialog isOpen onClose={vi.fn()} />);
    expect(screen.getByTestId('preset-create-pick-node-first')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' })).toBeDisabled();
  });

  it('shows the configuration editor once a node and version are known', () => {
    renderCreate();
    expect(screen.queryByTestId('preset-create-pick-node-first')).not.toBeInTheDocument();
  });

  it('sends targetNodeVersion and omits nodeVersionRange, so the API derives ^target', async () => {
    const user = userEvent.setup();
    renderCreate();

    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Archive');
    await user.click(screen.getByText('set-config'));
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' }));

    await waitFor(() => expect(createAsync).toHaveBeenCalled());
    const body = createAsync.mock.calls[0][0] as Record<string, unknown>;
    expect(body.nodeId).toBe('mediaconvert-submit');
    expect(body.targetNodeVersion).toBe('2.2.0');
    expect(body.configuration).toEqual({ codec: 'HEVC' });
    // Widening applicability is a deliberate act done from the edit dialog; a
    // create that guessed a range would claim validity it has not been tested for.
    expect('nodeVersionRange' in body).toBe(false);
  });

  it('splits tags and drops the empties', async () => {
    const user = userEvent.setup();
    renderCreate();

    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Archive');
    await user.type(screen.getByRole('textbox', { name: /TAGS_LABEL/ }), 'proxy, , hd ,');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' }));

    await waitFor(() => expect(createAsync).toHaveBeenCalled());
    expect((createAsync.mock.calls[0][0] as { tags: string[] }).tags).toEqual(['proxy', 'hd']);
  });

  it('omits scope entirely for a tenant preset', async () => {
    const user = userEvent.setup();
    renderCreate();

    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Archive');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' }));

    await waitFor(() => expect(createAsync).toHaveBeenCalled());
    expect('scope' in (createAsync.mock.calls[0][0] as object)).toBe(false);
  });

  it('sends scope=platform when a platform admin opts in', async () => {
    const user = userEvent.setup();
    renderCreate({ canAuthorPlatform: true });

    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Shared');
    await user.click(
      screen.getByRole('checkbox', { name: 'PRESETS.MANAGEMENT.CREATE_AS_PLATFORM' })
    );
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' }));

    await waitFor(() => expect(createAsync).toHaveBeenCalled());
    expect((createAsync.mock.calls[0][0] as { scope?: string }).scope).toBe('platform');
  });

  it('blocks submit while the configuration does not parse', async () => {
    const user = userEvent.setup();
    renderCreate();
    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Archive');

    await user.click(screen.getByText('break-config'));

    // Saving here would send the last VALID configuration and silently discard what
    // was typed.
    expect(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' })).toBeDisabled();
  });

  it('renders 422 field errors instead of a generic failure', async () => {
    const user = userEvent.setup();
    createAsync.mockRejectedValue(
      apiError(422, 'invalid', [{ field: 'outputs[0].codec', message: 'unsupported' }])
    );
    renderCreate();

    await user.type(screen.getByRole('textbox', { name: /NAME_LABEL/ }), 'Archive');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.CREATE_SUBMIT' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('outputs[0].codec');
    expect(alert).toHaveTextContent('unsupported');
  });

  it('clears the configuration when the node changes', async () => {
    const user = userEvent.setup();
    renderCreate();
    await user.click(screen.getByText('set-config'));
    await waitFor(() => {
      const last = configEditorProps.mock.calls[configEditorProps.mock.calls.length - 1][0] as {
        value: Record<string, unknown>;
      };
      expect(last.value).toEqual({ codec: 'HEVC' });
    });

    await pickOption(user, /SELECT_NODE/, 'FFmpeg');

    // The new node's schema shares no fields with the old one, so carrying values
    // across would submit a config the target node cannot validate.
    await waitFor(() => {
      const last = configEditorProps.mock.calls[configEditorProps.mock.calls.length - 1][0] as {
        nodeId: string;
        value: Record<string, unknown>;
      };
      expect(last.nodeId).toBe('ffmpeg');
      expect(last.value).toEqual({});
    });
  });
});

// ---------------------------------------------------------------------------
// Edit
// ---------------------------------------------------------------------------

describe('PresetEditDialog', () => {
  it('sends the revision it was seeded at, as the optimistic lock', async () => {
    const user = userEvent.setup();
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset({ revision: 7 })} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    const call = updateAsync.mock.calls[0][0] as { data: { expectedRevision: number } };
    expect(call.data.expectedRevision).toBe(7);
  });

  it('lets the applicability range be widened deliberately', async () => {
    const user = userEvent.setup();
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset()} />);

    const range = screen.getByRole('textbox', { name: /VERSION_RANGE_LABEL/ });
    await user.clear(range);
    await user.type(range, '>=2.0.0 <4.0.0');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    const call = updateAsync.mock.calls[0][0] as { data: { nodeVersionRange?: string } };
    expect(call.data.nodeVersionRange).toBe('>=2.0.0 <4.0.0');
  });

  it('omits an emptied range rather than sending a blank one', async () => {
    const user = userEvent.setup();
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset()} />);

    await user.clear(screen.getByRole('textbox', { name: /VERSION_RANGE_LABEL/ }));
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    const call = updateAsync.mock.calls[0][0] as { data: { nodeVersionRange?: string } };
    expect(call.data.nodeVersionRange).toBeUndefined();
  });

  it('shows the conflict prompt on a 409 instead of overwriting', async () => {
    const user = userEvent.setup();
    updateAsync.mockRejectedValue(apiError(409, 'conflict'));
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset()} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));

    expect(await screen.findByTestId('preset-edit-conflict')).toBeInTheDocument();
  });

  it('the conflict reload actually REFETCHES', async () => {
    const user = userEvent.setup();
    const refetch = vi.fn().mockResolvedValue({ data: preset({ revision: 9 }) });
    presetQuery.mockReturnValue({ data: undefined, isFetching: false, refetch });
    updateAsync.mockRejectedValue(apiError(409, 'conflict'));
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset()} />);
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));
    await screen.findByTestId('preset-edit-conflict');

    await user.click(screen.getByRole('button', { name: /CONFLICT_RELOAD/ }));

    // It used to only close the dialog, so the next open re-rendered the SAME stale
    // revision from cache and the very next save conflicted again.
    expect(refetch).toHaveBeenCalled();
  });

  it('stays on the conflict prompt when the reload itself fails', async () => {
    const user = userEvent.setup();
    // Seeding the form from the same stale revision that just conflicted would
    // guarantee a second conflict, so the prompt has to stay.
    const refetch = vi.fn().mockResolvedValue({ data: undefined });
    presetQuery.mockReturnValue({ data: undefined, isFetching: false, refetch });
    updateAsync.mockRejectedValue(apiError(409, 'conflict'));
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset()} />);
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));
    await screen.findByTestId('preset-edit-conflict');

    await user.click(screen.getByRole('button', { name: /CONFLICT_RELOAD/ }));

    await waitFor(() => expect(refetch).toHaveBeenCalled());
    expect(screen.getByTestId('preset-edit-conflict')).toBeInTheDocument();
  });

  it('reseeds the form from the fresh record and saves at the NEW revision', async () => {
    const user = userEvent.setup();
    const reloaded = preset({ revision: 9, name: 'Renamed by someone else' });
    const refetch = vi.fn().mockResolvedValue({ data: reloaded });
    presetQuery.mockReturnValue({ data: undefined, isFetching: false, refetch });
    updateAsync.mockRejectedValue(apiError(409, 'conflict'));
    render(<PresetEditDialog isOpen onClose={vi.fn()} preset={preset({ revision: 4 })} />);
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));
    await screen.findByTestId('preset-edit-conflict');

    // React Query would now also serve the fresh record from cache.
    presetQuery.mockReturnValue({ data: reloaded, isFetching: false, refetch });
    await user.click(screen.getByRole('button', { name: /CONFLICT_RELOAD/ }));

    await waitFor(() =>
      expect(screen.queryByTestId('preset-edit-conflict')).not.toBeInTheDocument()
    );
    expect(screen.getByRole('textbox', { name: /NAME_LABEL/ })).toHaveValue(
      'Renamed by someone else'
    );

    updateAsync.mockResolvedValue(preset());
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.EDIT_SUBMIT' }));
    await waitFor(() => expect(updateAsync).toHaveBeenCalledTimes(2));
    const second = updateAsync.mock.calls[1][0] as { data: { expectedRevision: number } };
    // The whole point: the retry carries the reloaded revision, not the stale one.
    expect(second.data.expectedRevision).toBe(9);
  });
});

// ---------------------------------------------------------------------------
// Publish
// ---------------------------------------------------------------------------

describe('PresetPublishDialog', () => {
  const platform = preset({ origin: 'platform', latestVersion: '1.2.0', partial: true });

  it('suggests the next MINOR of the latest published version', () => {
    render(<PresetPublishDialog isOpen onClose={vi.fn()} preset={platform} />);
    expect(screen.getByRole('textbox', { name: /PUBLISH_VERSION_LABEL/ })).toHaveValue('1.3.0');
  });

  it('suggests 1.0.0 for a first publish', () => {
    render(
      <PresetPublishDialog isOpen onClose={vi.fn()} preset={preset({ latestVersion: null })} />
    );
    expect(screen.getByRole('textbox', { name: /PUBLISH_VERSION_LABEL/ })).toHaveValue('1.0.0');
  });

  it('sends range, target and partial — not just version and configuration', async () => {
    const user = userEvent.setup();
    render(<PresetPublishDialog isOpen onClose={vi.fn()} preset={platform} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.PUBLISH_SUBMIT' }));

    await waitFor(() => expect(publishAsync).toHaveBeenCalled());
    const { data } = publishAsync.mock.calls[0][0] as {
      data: Record<string, unknown>;
    };
    // A published version is immutable: anything omitted here inherits the
    // pointer's current value permanently.
    expect(data).toMatchObject({
      version: '1.3.0',
      nodeVersionRange: '^2.0.0',
      targetNodeVersion: '2.2.0',
      partial: true,
    });
  });

  it('lets the authored-against node version be changed for the new version', async () => {
    const user = userEvent.setup();
    render(<PresetPublishDialog isOpen onClose={vi.fn()} preset={platform} />);

    const target = screen.getByRole('textbox', { name: /PUBLISH_TARGET_NODE_LABEL/ });
    await user.clear(target);
    await user.type(target, '3.0.0');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.PUBLISH_SUBMIT' }));

    await waitFor(() => expect(publishAsync).toHaveBeenCalled());
    const { data } = publishAsync.mock.calls[0][0] as { data: { targetNodeVersion?: string } };
    // The case publishing exists for: the NODE moved on.
    expect(data.targetNodeVersion).toBe('3.0.0');
  });

  it('says up front that a published version cannot be edited', () => {
    render(<PresetPublishDialog isOpen onClose={vi.fn()} preset={platform} />);
    expect(screen.getByText('PRESETS.MANAGEMENT.PUBLISH_IMMUTABLE')).toBeInTheDocument();
  });

  it('blocks submit on an empty version', async () => {
    const user = userEvent.setup();
    render(<PresetPublishDialog isOpen onClose={vi.fn()} preset={platform} />);

    await user.clear(screen.getByRole('textbox', { name: /PUBLISH_VERSION_LABEL/ }));

    expect(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.PUBLISH_SUBMIT' })
    ).toBeDisabled();
  });
});

// ---------------------------------------------------------------------------
// Copy
// ---------------------------------------------------------------------------

describe('PresetCopyDialog', () => {
  const shared = preset({ origin: 'system', name: 'Web proxy 720p', latestVersion: '1.0.0' });

  it('pre-fills a distinguishable name', () => {
    render(<PresetCopyDialog isOpen onClose={vi.fn()} preset={shared} />);
    // Not the source's name: the copy lands in the same list and would otherwise be
    // indistinguishable from what it was copied from.
    expect(screen.getByRole('textbox', { name: /NAME_LABEL/ })).toHaveValue(
      'PRESETS.MANAGEMENT.COPY_DEFAULT_NAME'
    );
  });

  it('sends the name and description instead of an empty body', async () => {
    const user = userEvent.setup();
    render(<PresetCopyDialog isOpen onClose={vi.fn()} preset={shared} />);

    const name = screen.getByRole('textbox', { name: /NAME_LABEL/ });
    await user.clear(name);
    await user.type(name, 'My proxy');
    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.COPY_SUBMIT' }));

    await waitFor(() => expect(copyAsync).toHaveBeenCalled());
    expect(copyAsync.mock.calls[0][0]).toEqual({
      presetId: 'web-proxy',
      data: { name: 'My proxy', description: 'H.264 720p proxy' },
    });
  });

  it('surfaces a 409 name clash so the user can rename rather than guess', async () => {
    const user = userEvent.setup();
    copyAsync.mockRejectedValue(apiError(409, 'A preset named "My proxy" already exists'));
    render(<PresetCopyDialog isOpen onClose={vi.fn()} preset={shared} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.COPY_SUBMIT' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('already exists');
  });

  it('blocks submit on an empty name', async () => {
    const user = userEvent.setup();
    render(<PresetCopyDialog isOpen onClose={vi.fn()} preset={shared} />);

    await user.clear(screen.getByRole('textbox', { name: /NAME_LABEL/ }));

    expect(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.COPY_SUBMIT' })).toBeDisabled();
  });
});

// ---------------------------------------------------------------------------
// Sunset
// ---------------------------------------------------------------------------

describe('PresetSunsetDialog', () => {
  const announced = preset({
    origin: 'platform',
    ownerTenantId: null,
    sunsetAt: '2026-12-01T00:00:00.000Z',
    sunsetNote: 'Superseded by web-proxy-1080p',
  });
  const notAnnounced = preset({ origin: 'platform', ownerTenantId: null });

  it('seeds the form from the existing announcement', () => {
    render(<PresetSunsetDialog isOpen onClose={vi.fn()} preset={announced} />);

    expect(screen.getByRole('textbox', { name: /SUNSET_NOTE_LABEL/ })).toHaveValue(
      'Superseded by web-proxy-1080p'
    );
  });

  it('sends an ABSOLUTE instant, so the badge means the same thing in every timezone', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<PresetSunsetDialog isOpen onClose={onClose} preset={announced} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.SUNSET_SUBMIT' }));

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    // The picker collects a LOCAL date and time, which is the right thing to ask a
    // human; the conversion happens in the dialog. A local wall-clock string stored
    // verbatim would move the "has this passed?" boundary by the reader's offset.
    expect(updateAsync.mock.calls[0][0]).toEqual({
      nodeId: 'mediaconvert-submit',
      presetId: 'web-proxy',
      data: {
        sunsetAt: '2026-12-01T00:00:00.000Z',
        sunsetNote: 'Superseded by web-proxy-1080p',
      },
    });
    expect(onClose).toHaveBeenCalled();
  });

  it('cancels with an empty string, which is the only way to say "cancel"', async () => {
    const user = userEvent.setup();
    render(<PresetSunsetDialog isOpen onClose={vi.fn()} preset={announced} />);

    await user.click(
      screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.SUNSET_CLEAR_ACTION' })
    );

    await waitFor(() => expect(updateAsync).toHaveBeenCalled());
    // `undefined` already means "leave unchanged" on a PATCH, so cancellation needs
    // its own value.
    expect(updateAsync.mock.calls[0][0].data).toEqual({ sunsetAt: '', sunsetNote: '' });
  });

  it('does not offer to cancel an announcement that was never made', () => {
    render(<PresetSunsetDialog isOpen onClose={vi.fn()} preset={notAnnounced} />);

    expect(
      screen.queryByRole('button', { name: 'PRESETS.MANAGEMENT.SUNSET_CLEAR_ACTION' })
    ).not.toBeInTheDocument();
  });

  it('blocks submit until a date is chosen', () => {
    render(<PresetSunsetDialog isOpen onClose={vi.fn()} preset={notAnnounced} />);

    // A note with no date is rejected by the API (it is an announcement with no
    // deadline), so the dialog must not be able to send one.
    expect(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.SUNSET_SUBMIT' })).toBeDisabled();
  });

  it('says out loud that the date does not withdraw the preset', () => {
    render(<PresetSunsetDialog isOpen onClose={vi.fn()} preset={notAnnounced} />);

    // Without this, the reasonable reading of "sunset date" is "it stops working
    // then", and an owner would set the date expecting enforcement that does not
    // exist — nothing here runs on a schedule.
    expect(screen.getByText('PRESETS.MANAGEMENT.SUNSET_DATE_HINT')).toBeInTheDocument();
  });

  it('reports a failure instead of closing on it', async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    updateAsync.mockRejectedValue(apiError(403, 'requires the platform.nodes capability'));
    render(<PresetSunsetDialog isOpen onClose={onClose} preset={announced} />);

    await user.click(screen.getByRole('button', { name: 'PRESETS.MANAGEMENT.SUNSET_SUBMIT' }));

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'requires the platform.nodes capability'
    );
    expect(onClose).not.toHaveBeenCalled();
  });
});
