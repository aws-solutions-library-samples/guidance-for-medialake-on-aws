import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

const { setDirtyMock, requestTransitionMock } = vi.hoisted(() => ({
  setDirtyMock: vi.fn(),
  requestTransitionMock: vi.fn(async (transition: () => void) => {
    transition();
    return true;
  }),
}));
vi.mock('../../../../context/SegmentEditorGuardContext', () => ({
  useSegmentEditorGuard: () => ({
    isDirty: false,
    setDirty: setDirtyMock,
    requestTransition: requestTransitionMock,
  }),
}));

// The lane block's labels, in the user's language: a catalog read, so each case states its own.
const laneDisplay = vi.hoisted(() => ({
  labels: new Map<string, { displayName: string }>(),
}));
vi.mock('../../../../api/namespace-catalog', () => ({
  useNamespaceFieldDisplay: () => ({
    order: [],
    showOf: () => 'card',
    unnamedKeys: 'more',
    jobs: new Map(),
    formats: new Map(),
    labels: laneDisplay.labels,
  }),
}));

const saveMutate = vi.fn();
vi.mock('../../../../api/segment-write', async () => {
  const actual = await vi.importActual<typeof import('../../../../api/segment-write')>(
    '../../../../api/segment-write'
  );
  return {
    ...actual,
    useSaveMarkerEdit: () => ({ mutate: saveMutate, isPending: false }),
  };
});

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { success: toastSuccess, error: toastError } };
});

import { MarkerEditor, MarkerInspection } from '../MarkerEditor';
import { StaleBaseError } from '../../../../api/segment-write';
import type { MarkerBar, SegmentItem } from '../../../../api/segments';
import type { MarkerSelection } from '../../../../store/assetDetailStore';

const selection: MarkerSelection = {
  assetId: 'ast-1',
  barId: 'audio.transcript#production',
  segmentId: 'line-1',
  startMs: 2000,
  origin: 'panel',
};

function bar(over: Partial<MarkerBar> = {}): MarkerBar {
  return {
    id: selection.barId,
    namespace: 'audio.transcript',
    alias: 'production',
    visibilityKey: 'audio.transcript',
    label: 'Transcript',
    group: 'Audio',
    order: 1,
    version: 4,
    colorToken: 'speech',
    markerCount: 1,
    flattenedCount: 0,
    editable: true,
    editEndpoint: 'assets/{assetId}/segments/edit',
    editableFields: ['label', 'notes'],
    editability: {
      state: 'editable',
      writeMode: 'direct',
      endpoint: 'assets/{assetId}/segments/edit',
      fields: [
        {
          name: 'label',
          displayName: 'Label',
          type: 'string',
          required: true,
          constraints: { maxLength: 80 },
        },
        {
          name: 'notes',
          displayName: 'Notes',
          type: 'string',
          required: false,
          multiline: true,
          constraints: {},
        },
        {
          name: 'score',
          displayName: 'Score',
          type: 'number',
          required: false,
          constraints: { min: 0, max: 10, step: 0.5 },
        },
        {
          name: 'kind',
          displayName: 'Kind',
          type: 'enum',
          required: true,
          enum: ['news', 'sport'],
          constraints: {},
        },
        {
          name: 'featured',
          displayName: 'Featured',
          type: 'boolean',
          required: false,
          constraints: {},
        },
        {
          name: 'geometry',
          displayName: 'Geometry',
          type: 'object',
          required: false,
          constraints: {},
        },
      ],
    },
    defaultVisible: true,
    ...over,
  };
}

const row: SegmentItem = {
  id: 'line-1',
  timeRange: null,
  startMs: 2000,
  endMs: 9000,
  digest: 'd1a2b3c4d5e6f708',
  payload: {
    label: 'Dawn breaks.',
    notes: 'Original note',
    score: 3,
    kind: 'news',
    featured: false,
    geometry: { x: 1 },
  },
  createdBy: 'usr-1',
  createdByType: 'user',
};

function mount(over?: {
  bar?: MarkerBar;
  onClose?: () => void;
  onOpenDiff?: (ns: string) => void;
}) {
  return render(
    <MarkerEditor
      assetId="ast-1"
      selection={selection}
      bar={over?.bar ?? bar()}
      row={row}
      onClose={over?.onClose ?? vi.fn()}
      onOpenDiff={over?.onOpenDiff}
    />
  );
}

function saveCall() {
  const call = saveMutate.mock.calls[saveMutate.mock.calls.length - 1];
  if (!call) throw new Error('save not called');
  return { input: call[0], handlers: call[1] as Record<string, (value: unknown) => void> };
}

afterEach(() => {
  cleanup();
  saveMutate.mockReset();
  toastSuccess.mockReset();
  toastError.mockReset();
  setDirtyMock.mockReset();
  requestTransitionMock.mockClear();
});

describe('MarkerInspection', () => {
  it('inspects without opening a form and offers explicit edit for supported descriptors', async () => {
    const onEdit = vi.fn();
    render(<MarkerInspection bar={bar()} selection={selection} onEdit={onEdit} />);

    expect(screen.getByTestId('marker-inspection')).toBeInTheDocument();
    expect(screen.queryByTestId('marker-editor')).toBeNull();
    await userEvent.click(screen.getByTestId('marker-edit-open'));
    expect(onEdit).toHaveBeenCalledOnce();
  });

  it.each([
    ['no_grant', 'EDIT_REASON_NO_GRANT'],
    ['schema_readonly', 'EDIT_REASON_SCHEMA_READONLY'],
    ['schema_unavailable', 'EDIT_REASON_SCHEMA_UNAVAILABLE'],
    ['unsupported_controls', 'EDIT_REASON_UNSUPPORTED'],
  ] as const)('shows a reasoned lock for %s', (state, key) => {
    render(
      <MarkerInspection
        bar={bar({ editable: false, editability: { state, fields: [] } })}
        selection={selection}
        onEdit={vi.fn()}
      />
    );
    expect(screen.getByTestId('marker-edit-lock')).toHaveTextContent(key);
    expect(screen.queryByTestId('marker-edit-open')).toBeNull();
  });
});

describe('MarkerEditor fields and intent', () => {
  it('clears the dirty guard when its editor owner tears down', async () => {
    const view = mount();
    await userEvent.type(screen.getByRole('textbox', { name: 'Label' }), ' changed');
    await waitFor(() => expect(setDirtyMock).toHaveBeenLastCalledWith(true));

    view.unmount();

    expect(setDirtyMock).toHaveBeenLastCalledWith(false);
  });

  it('maps schema descriptors to text, multiline, number, select and switch controls', () => {
    mount();

    expect(screen.getByRole('textbox', { name: 'Label' })).toHaveValue('Dawn breaks.');
    expect(screen.getByRole('textbox', { name: 'Notes' }).tagName).toBe('TEXTAREA');
    expect(screen.getByRole('spinbutton', { name: 'Score' })).toHaveValue(3);
    expect(screen.getByRole('button', { name: /Kind/ })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Featured' })).not.toBeChecked();
    expect(screen.getByTestId('marker-edit-unsupported-geometry')).toHaveTextContent('{"x":1}');
  });

  it('labels a field with the catalog name in the user’s language, else the descriptor’s', () => {
    laneDisplay.labels = new Map([['label', { displayName: 'Étiquette' }]]);
    try {
      mount();
      expect(screen.getByRole('textbox', { name: 'Étiquette' })).toBeInTheDocument();
      // `notes` has no catalog name here, so the descriptor's own name stands.
      expect(screen.getByRole('textbox', { name: 'Notes' })).toBeInTheDocument();
    } finally {
      laneDisplay.labels = new Map();
    }
  });

  it('uses production/direct action labels and posts only typed changed fields', async () => {
    mount();
    await userEvent.clear(screen.getByRole('textbox', { name: 'Label' }));
    await userEvent.type(screen.getByRole('textbox', { name: 'Label' }), 'Morning');
    await userEvent.clear(screen.getByRole('spinbutton', { name: 'Score' }));
    await userEvent.type(screen.getByRole('spinbutton', { name: 'Score' }), '4.5');
    await userEvent.click(screen.getByRole('switch', { name: 'Featured' }));
    await userEvent.click(screen.getByTestId('marker-edit-save'));

    expect(saveCall().input).toEqual({
      namespace: 'audio.transcript',
      segmentId: 'line-1',
      startMs: 2000,
      baseDigest: 'd1a2b3c4d5e6f708',
      base: { alias: 'production', version: 4 },
      changes: { label: 'Morning', score: 4.5, featured: true },
      destination: 'auto',
    });
    expect(screen.getByTestId('marker-edit-save')).toHaveTextContent('EDIT_PUBLISH_UPDATE');
    expect(screen.getByTestId('marker-edit-save-draft')).toHaveTextContent(
      'EDIT_SAVE_AS_DRAFT_SHORT'
    );
  });

  it('allows a valid edit when an untouched stored field violates a newer constraint', async () => {
    const fields = bar().editability!.fields.map((field) =>
      field.name === 'label' ? { ...field, constraints: { maxLength: 5 } } : field
    );
    mount({ bar: bar({ editability: { ...bar().editability!, fields } }) });

    await userEvent.type(screen.getByRole('textbox', { name: 'Notes' }), ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));

    expect(saveCall().input).toMatchObject({
      changes: { notes: 'Original note changed' },
    });
  });

  it('uses authoritative projected write mode and fails closed when it is absent', () => {
    const reviewBar = bar({
      editability: { ...bar().editability!, writeMode: 'review' },
    });
    const { rerender } = mount({ bar: reviewBar });
    expect(screen.getByTestId('marker-edit-save')).toHaveTextContent('EDIT_SUBMIT_REVIEW');
    expect(screen.getByTestId('marker-edit-policy')).toBeInTheDocument();
    expect(screen.queryByTestId('marker-edit-save-draft')).toBeNull();

    rerender(
      <MarkerEditor
        assetId="ast-1"
        selection={selection}
        bar={bar({ editability: { ...bar().editability!, writeMode: undefined } })}
        row={row}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByTestId('marker-edit-save')).toHaveTextContent('EDIT_SUBMIT_REVIEW');

    rerender(
      <MarkerEditor
        assetId="ast-1"
        selection={{ ...selection, barId: 'candidate' }}
        bar={bar({ id: 'candidate', alias: 'candidate', version: 5 })}
        row={row}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByTestId('marker-edit-save')).toHaveTextContent('EDIT_UPDATE_DRAFT');
  });

  it('bases every edit on the row it read, whatever bar it was opened from', async () => {
    // The lane model has no candidate slot to guard: an edit is refused only if THIS ROW
    // changed since it was read, so the row's digest is the precondition for a
    // candidate bar and a production bar alike.
    const view = mount({ bar: bar({ alias: 'candidate', version: 5 }) });
    await userEvent.type(screen.getByRole('textbox', { name: 'Notes' }), ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));
    expect(saveCall().input).toMatchObject({ startMs: 2000, baseDigest: 'd1a2b3c4d5e6f708' });

    view.unmount();
    mount({ bar: bar({ outstandingCandidate: { version: 8, markerCount: 40 } }) });
    await userEvent.type(screen.getByRole('textbox', { name: 'Notes' }), ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));
    await userEvent.click(screen.getByTestId('marker-edit-confirm'));
    expect(saveCall().input).toMatchObject({ startMs: 2000, baseDigest: 'd1a2b3c4d5e6f708' });
  });

  it('clears an armed destructive confirmation when a field changes', async () => {
    mount({ bar: bar({ outstandingCandidate: { version: 5, markerCount: 40 } }) });
    const label = screen.getByRole('textbox', { name: 'Label' });
    await userEvent.type(label, '!');
    await userEvent.click(screen.getByTestId('marker-edit-save'));
    expect(screen.getByTestId('marker-edit-confirm')).toBeInTheDocument();

    await userEvent.type(label, '!');
    expect(screen.queryByTestId('marker-edit-confirm')).toBeNull();
    expect(saveMutate).not.toHaveBeenCalled();
  });
});

describe('MarkerEditor failure retention', () => {
  it('retains the draft and offers comparison after a stale conflict', async () => {
    const onOpenDiff = vi.fn();
    mount({ onOpenDiff });
    const notes = screen.getByRole('textbox', { name: 'Notes' });
    await userEvent.type(notes, ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));

    act(() =>
      saveCall().handlers.onError(
        new StaleBaseError({
          namespace: 'audio.transcript',
          baseAlias: 'production',
          baseVersion: 4,
          currentVersion: 6,
        })
      )
    );

    expect(notes).toHaveValue('Original note changed');
    expect(screen.getByTestId('marker-edit-stale-base')).toHaveTextContent('4');
    await userEvent.click(screen.getByTestId('marker-edit-stale-diff'));
    expect(onOpenDiff).toHaveBeenCalledWith('audio.transcript');
  });

  it('maps non-editable field details inline without losing the draft', async () => {
    mount();
    const notes = screen.getByRole('textbox', { name: 'Notes' });
    await userEvent.type(notes, ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));

    act(() =>
      saveCall().handlers.onError({
        status: 422,
        code: 'SEGMENT_FIELD_NOT_EDITABLE',
        message: 'one or more changed fields are not schema-editable; nothing was written',
        details: { namespace: 'audio.transcript', fields: ['notes'] },
        validationErrors: [
          {
            field: 'notes',
            message: 'field is not editable in the active schema',
          },
        ],
      })
    );

    expect(notes).toHaveValue('Original note changed');
    expect(screen.getByRole('alert')).toHaveTextContent(
      'field is not editable in the active schema'
    );
    expect(screen.getByRole('textbox', { name: 'Notes' })).toHaveAttribute('aria-invalid', 'true');
  });

  it('retains the draft after a generic permission or validation failure', async () => {
    mount();
    const notes = screen.getByRole('textbox', { name: 'Notes' });
    await userEvent.type(notes, ' changed');
    await userEvent.click(screen.getByTestId('marker-edit-save'));
    act(() => saveCall().handlers.onError(new Error('forbidden')));

    expect(notes).toHaveValue('Original note changed');
    expect(toastError).toHaveBeenCalled();
  });
});
