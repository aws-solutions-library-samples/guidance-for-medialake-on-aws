/**
 * ConditionalBranchRulesField — Unit Tests
 *
 * Validates the rule CRUD UI, validation logic, handle-recompute wiring,
 * and i18n surface for the conditional-branch node's custom field renderer.
 *
 * Covers:
 *  - Rule CRUD (add / remove / reorder)
 *  - Non-deletable default output (always present in static outputs, not in UI)
 *  - Live handle recompute on branches change (via recomputeDynamicOutputs)
 *  - Duplicate label blocked (client-side validation)
 *  - Branch ID slug validation (^[a-z0-9_-]{1,57}$)
 *  - Numeric operator requires numeric value
 *  - Regex operator validates pattern (new RegExp)
 *  - Exists/notExists hide the value field
 *  - Max branches capped at 20
 *  - Shadow / ordering warnings surfaced from detectShadows
 *  - Test-payload simulator (route to branch / default, invalid JSON, no branches)
 */

import { render, screen, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';
import {
  ConditionalBranchRulesField,
  type BranchRule,
} from '../components/fields/ConditionalBranchRulesField';
import { recomputeDynamicOutputs, type DynamicOutputSpec } from '../utils/dynamicOutputs';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      // Return a minimal translation — just the last segment of the key
      // so assertions can check stable strings without full locale data.
      const last = key.split('.').pop() ?? key;
      if (opts && typeof opts.count === 'number') return `${last}:${opts.count}`;
      return last;
    },
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

// Helpers

function buildBranch(overrides: Partial<BranchRule> = {}): BranchRule {
  return {
    id: 'branch_1',
    label: 'My Branch',
    field: 'asset.status',
    operator: 'eq',
    value: 'active',
    ...overrides,
  };
}

function renderField(
  branches: BranchRule[],
  onChange: (b: BranchRule[]) => void,
  opts: { disabled?: boolean; submitted?: boolean } = {}
) {
  return render(
    <ConditionalBranchRulesField
      value={branches}
      onChange={onChange}
      disabled={opts.disabled ?? false}
      submitted={opts.submitted ?? false}
    />
  );
}

/** The conditional-branch dynamic-output spec (mirrors the manifest). */
const BRANCH_SPEC: DynamicOutputSpec = {
  enabled: true,
  mode: 'field_driven',
  sourceField: 'branches',
  outputTemplate: {
    namePrefix: 'branch_',
    nameFrom: 'id',
    types: ['any'],
    labelFrom: 'label',
  },
  minOutputs: 1,
  maxOutputs: 20,
  staticOutputs: ['default'],
};

// 1. Empty state

describe('empty state', () => {
  it('renders empty hint when no branches provided', () => {
    renderField([], vi.fn());
    expect(screen.getByText('EMPTY_HINT')).toBeTruthy();
  });

  it('shows an "Add Branch" button', () => {
    renderField([], vi.fn());
    expect(screen.getByText('ADD_BRANCH')).toBeTruthy();
  });
});

// 2. Add branch

describe('add branch', () => {
  it('calls onChange with one new branch when Add Branch is pressed', () => {
    const onChange = vi.fn();
    renderField([], onChange);
    fireEvent.click(screen.getByText('ADD_BRANCH'));
    expect(onChange).toHaveBeenCalledOnce();
    const next = onChange.mock.calls[0][0] as BranchRule[];
    expect(next).toHaveLength(1);
    expect(next[0].id).toMatch(/^[a-z0-9_-]+$/);
    expect(next[0].operator).toBe('eq');
  });

  // The id names the output handle (`branch_{id}`) edges attach to. It is
  // assigned, never asked for, and must not collide with a branch the node
  // already holds — a loaded pipeline or a hand-authored body.
  it('assigns the lowest free branch id, skipping ids the node already holds', () => {
    const onChange = vi.fn();
    renderField([buildBranch({ id: 'branch_1' }), buildBranch({ id: 'branch_3' })], onChange);
    fireEvent.click(screen.getByText('ADD_BRANCH'));
    const next = onChange.mock.calls[0][0] as BranchRule[];
    expect(next.map((b) => b.id)).toEqual(['branch_1', 'branch_3', 'branch_2']);
  });

  it('offers no editable id field and states the handle instead', () => {
    renderField([buildBranch({ id: 'hot' })], vi.fn());
    expect(screen.queryByLabelText('ID')).toBeNull();
    expect(screen.getByText('HANDLE_IS')).toBeTruthy();
  });

  it('disables Add Branch when 20 branches exist', () => {
    const branches = Array.from({ length: 20 }, (_, i) =>
      buildBranch({ id: `b${i}`, label: `Branch ${i}` })
    );
    const onChange = vi.fn();
    renderField(branches, onChange);
    const addBtn = screen.getByText('ADD_BRANCH').closest('button');
    expect(addBtn).toBeDefined();
    expect(addBtn?.disabled).toBe(true);
  });
});

// 3. Remove branch

describe('remove branch', () => {
  it('calls onChange without the removed branch', () => {
    const branches = [buildBranch({ id: 'keep' }), buildBranch({ id: 'remove', label: 'Remove' })];
    const onChange = vi.fn();
    renderField(branches, onChange);

    // Find all remove buttons (aria-label ends with "REMOVE" from mock t())
    const removeBtns = screen.getAllByLabelText('REMOVE');
    // Click the second one (index 1 = "Remove" branch)
    fireEvent.click(removeBtns[1]);

    expect(onChange).toHaveBeenCalledOnce();
    const next = onChange.mock.calls[0][0] as BranchRule[];
    expect(next).toHaveLength(1);
    expect(next[0].id).toBe('keep');
  });
});

// 4. Reorder branches

describe('reorder branches', () => {
  it('moves a branch up when Move Up is pressed', () => {
    const branches = [
      buildBranch({ id: 'first', label: 'First' }),
      buildBranch({ id: 'second', label: 'Second' }),
    ];
    const onChange = vi.fn();
    renderField(branches, onChange);

    // Second branch: its move-up button should not be disabled
    const moveUpBtns = screen.getAllByLabelText('MOVE_UP');
    fireEvent.click(moveUpBtns[1]); // move "second" up

    expect(onChange).toHaveBeenCalledOnce();
    const next = onChange.mock.calls[0][0] as BranchRule[];
    expect(next[0].id).toBe('second');
    expect(next[1].id).toBe('first');
  });

  it('moves a branch down when Move Down is pressed', () => {
    const branches = [
      buildBranch({ id: 'first', label: 'First' }),
      buildBranch({ id: 'second', label: 'Second' }),
    ];
    const onChange = vi.fn();
    renderField(branches, onChange);

    const moveDownBtns = screen.getAllByLabelText('MOVE_DOWN');
    fireEvent.click(moveDownBtns[0]); // move "first" down

    expect(onChange).toHaveBeenCalledOnce();
    const next = onChange.mock.calls[0][0] as BranchRule[];
    expect(next[0].id).toBe('second');
    expect(next[1].id).toBe('first');
  });
});

// 5. Default output — non-deletable / always present

describe('default output handle is non-deletable', () => {
  it('does NOT render a "default" branch row in the UI', () => {
    // The "default" static output lives in the manifest's static_outputs,
    // not in the branches array — so no UI row for it should appear.
    const branches = [buildBranch({ id: 'custom', label: 'Custom' })];
    renderField(branches, vi.fn());

    // There should be only one Remove button (for the one user-defined branch)
    const removeBtns = screen.getAllByLabelText('REMOVE');
    expect(removeBtns).toHaveLength(1);
  });

  it('recomputeDynamicOutputs always excludes "default" from dynamic outputs', () => {
    const branches: BranchRule[] = [
      buildBranch({ id: 'hot', label: 'Hot' }),
      buildBranch({ id: 'cold', label: 'Cold' }),
    ];
    const outputs = recomputeDynamicOutputs(BRANCH_SPEC, { branches });
    const ids = outputs.map((o) => o.id);
    expect(ids).not.toContain('default');
    expect(ids).toContain('branch_hot');
    expect(ids).toContain('branch_cold');
  });
});

// 6. Live handle recompute — branches → dynamic outputs

describe('dynamic handle recompute from branches', () => {
  it('produces one dynamic output per branch, named branch_{id}', () => {
    const branches: BranchRule[] = [
      buildBranch({ id: 'alpha', label: 'Alpha' }),
      buildBranch({ id: 'beta', label: 'Beta' }),
    ];
    const outputs = recomputeDynamicOutputs(BRANCH_SPEC, { branches });
    expect(outputs).toHaveLength(2);
    expect(outputs[0]).toEqual({ id: 'branch_alpha', label: 'Alpha', matchValue: 'alpha' });
    expect(outputs[1]).toEqual({ id: 'branch_beta', label: 'Beta', matchValue: 'beta' });
  });

  it('produces zero dynamic outputs for empty branches array', () => {
    const outputs = recomputeDynamicOutputs(BRANCH_SPEC, { branches: [] });
    expect(outputs).toHaveLength(0);
  });

  it('sanitizes branch id to derive handle id (spaces → underscores)', () => {
    const branches: BranchRule[] = [buildBranch({ id: 'my branch', label: 'Test' })];
    const outputs = recomputeDynamicOutputs(BRANCH_SPEC, { branches });
    expect(outputs[0].id).toBe('branch_my_branch');
  });

  it('clamps to maxOutputs (20)', () => {
    const branches: BranchRule[] = Array.from({ length: 25 }, (_, i) =>
      buildBranch({ id: `b${i}`, label: `B${i}` })
    );
    const outputs = recomputeDynamicOutputs(BRANCH_SPEC, { branches });
    expect(outputs).toHaveLength(20);
  });
});

// 7. Duplicate label validation

describe('duplicate label validation', () => {
  it('shows duplicate-label error when submitted with duplicate labels', () => {
    const branches = [
      buildBranch({ id: 'a', label: 'Shared' }),
      buildBranch({ id: 'b', label: 'Shared' }),
    ];
    renderField(branches, vi.fn(), { submitted: true });

    // Both branches should show LABEL_DUPLICATE error
    const errors = screen.getAllByText('LABEL_DUPLICATE');
    expect(errors.length).toBeGreaterThanOrEqual(1);
  });

  it('does NOT show duplicate-label error for unique labels', () => {
    const branches = [
      buildBranch({ id: 'a', label: 'Alpha' }),
      buildBranch({ id: 'b', label: 'Beta' }),
    ];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('LABEL_DUPLICATE')).toBeNull();
  });
});

// 8. Branch ID slug validation

describe('branch id slug validation', () => {
  it('shows ID_INVALID when submitted with an invalid id', () => {
    const branches = [buildBranch({ id: 'INVALID ID!' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.getByText('ID_INVALID')).toBeTruthy();
  });

  it('does NOT show ID_INVALID for a valid slug', () => {
    const branches = [buildBranch({ id: 'valid-slug_123' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('ID_INVALID')).toBeNull();
  });

  it('shows ID_REQUIRED when submitted with empty id', () => {
    const branches = [buildBranch({ id: '' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.getByText('ID_REQUIRED')).toBeTruthy();
  });
});

// 9. Numeric operator validation

describe('numeric operator validation', () => {
  it.each(['gt', 'gte', 'lt', 'lte'] as const)(
    'shows NUMERIC_VALUE_REQUIRED for operator %s when value is non-numeric',
    (operator) => {
      const branches = [buildBranch({ operator, value: 'not-a-number' })];
      renderField(branches, vi.fn(), { submitted: true });
      expect(screen.getByText('NUMERIC_VALUE_REQUIRED')).toBeTruthy();
    }
  );

  it('does NOT show NUMERIC_VALUE_REQUIRED when value is numeric', () => {
    const branches = [buildBranch({ operator: 'gt', value: '42' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('NUMERIC_VALUE_REQUIRED')).toBeNull();
  });
});

// 10. Exists / notExists hide the value field

describe('exists / notExists operators hide value field', () => {
  it('does not show VALUE_REQUIRED error for exists operator', () => {
    const branches = [buildBranch({ operator: 'exists', value: undefined })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('VALUE_REQUIRED')).toBeNull();
  });

  it('does not show VALUE_REQUIRED error for notExists operator', () => {
    const branches = [buildBranch({ operator: 'notExists', value: undefined })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('VALUE_REQUIRED')).toBeNull();
  });
});

// 11. Regex operator validation

describe('regex operator validation', () => {
  it('shows INVALID_REGEX for an invalid regex pattern', () => {
    const branches = [buildBranch({ operator: 'regex', value: '[unclosed' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.getByText('INVALID_REGEX')).toBeTruthy();
  });

  it('does NOT show INVALID_REGEX for a valid regex pattern', () => {
    const branches = [buildBranch({ operator: 'regex', value: '^[a-z]+$' })];
    renderField(branches, vi.fn(), { submitted: true });
    expect(screen.queryByText('INVALID_REGEX')).toBeNull();
  });
});

// 12. Value field absent for exists/notExists

describe('value field visibility', () => {
  it('hides the value input for exists operator', () => {
    const branches = [buildBranch({ operator: 'exists', value: undefined })];
    renderField(branches, vi.fn());
    // The value input label "VALUE" should not appear
    expect(screen.queryByLabelText('VALUE')).toBeNull();
  });

  it('shows the value input for eq operator', () => {
    const branches = [buildBranch({ operator: 'eq', value: 'hello' })];
    renderField(branches, vi.fn());
    expect(screen.getByLabelText('VALUE')).toBeTruthy();
  });
});

// 13. Default output note always visible

describe('default output note', () => {
  it('always renders the default output explanation note', () => {
    renderField([], vi.fn());
    expect(screen.getByText('DEFAULT_OUTPUT_NOTE')).toBeTruthy();
  });

  it('renders the default output note even with branches present', () => {
    renderField([buildBranch()], vi.fn());
    expect(screen.getByText('DEFAULT_OUTPUT_NOTE')).toBeTruthy();
  });
});

// 14. Shadow / ordering warnings

describe('shadow / ordering warnings', () => {
  it('shows a shadow warning when an earlier exists-rule shadows a later same-field rule', () => {
    const branches = [
      buildBranch({
        id: 'a',
        label: 'Has Status',
        field: 'asset.status',
        operator: 'exists',
        value: undefined,
      }),
      buildBranch({
        id: 'b',
        label: 'Active',
        field: 'asset.status',
        operator: 'eq',
        value: 'active',
      }),
    ];
    renderField(branches, vi.fn());
    // SHADOW.HEADER + SHADOW.ITEM (both branches have labels)
    expect(screen.getByText('HEADER')).toBeTruthy();
    expect(screen.getByText('ITEM')).toBeTruthy();
  });

  it('does NOT show shadow warnings when branches target different fields', () => {
    const branches = [
      buildBranch({ id: 'a', label: 'A', field: 'asset.type', operator: 'eq', value: 'video' }),
      buildBranch({ id: 'b', label: 'B', field: 'asset.status', operator: 'eq', value: 'active' }),
    ];
    renderField(branches, vi.fn());
    expect(screen.queryByText('HEADER')).toBeNull();
  });

  it('uses the unlabeled message when a shadowed branch has no label', () => {
    const branches = [
      buildBranch({ id: 'a', label: '', field: 'f', operator: 'exists', value: undefined }),
      buildBranch({ id: 'b', label: '', field: 'f', operator: 'eq', value: 'x' }),
    ];
    renderField(branches, vi.fn());
    expect(screen.getByText('ITEM_UNLABELED')).toBeTruthy();
  });
});

// 15. Test-payload simulator

describe('test-payload simulator', () => {
  it('hides the simulator panel by default', () => {
    renderField([buildBranch()], vi.fn());
    // SIMULATOR.TITLE only renders when the panel is open
    expect(screen.queryByText('TITLE')).toBeNull();
  });

  it('reveals the payload input when the simulator toggle is switched on', async () => {
    const user = userEvent.setup();
    renderField([buildBranch()], vi.fn());
    await user.click(screen.getByRole('switch', { name: 'TOGGLE' }));
    expect(screen.getByText('TITLE')).toBeTruthy();
    expect(document.querySelector('textarea')).not.toBeNull();
  });

  it('routes a matching payload to the first matching branch', async () => {
    const user = userEvent.setup();
    const branches = [
      buildBranch({
        id: 'active',
        label: 'Active',
        field: 'status',
        operator: 'eq',
        value: 'active',
      }),
    ];
    renderField(branches, vi.fn());
    await user.click(screen.getByRole('switch', { name: 'TOGGLE' }));

    const textarea = document.querySelector('textarea');
    expect(textarea).not.toBeNull();
    fireEvent.change(textarea!, { target: { value: '{"status":"active"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'RUN' }));

    expect(screen.getByText('RESULT_MATCHED')).toBeTruthy();
    expect(screen.getByText('MATCHED')).toBeTruthy();
  });

  it('routes a non-matching payload to the default output', async () => {
    const user = userEvent.setup();
    const branches = [
      buildBranch({
        id: 'active',
        label: 'Active',
        field: 'status',
        operator: 'eq',
        value: 'active',
      }),
    ];
    renderField(branches, vi.fn());
    await user.click(screen.getByRole('switch', { name: 'TOGGLE' }));

    const textarea = document.querySelector('textarea');
    fireEvent.change(textarea!, { target: { value: '{"status":"archived"}' } });
    fireEvent.click(screen.getByRole('button', { name: 'RUN' }));

    expect(screen.getByText('RESULT_DEFAULT')).toBeTruthy();
    expect(screen.getByText('NOT_MATCHED')).toBeTruthy();
  });

  it('shows an error for invalid JSON', async () => {
    const user = userEvent.setup();
    renderField([buildBranch()], vi.fn());
    await user.click(screen.getByRole('switch', { name: 'TOGGLE' }));

    const textarea = document.querySelector('textarea');
    fireEvent.change(textarea!, { target: { value: 'not valid json' } });
    fireEvent.click(screen.getByRole('button', { name: 'RUN' }));

    expect(screen.getByText('INVALID_JSON')).toBeTruthy();
  });

  it('shows NO_BRANCHES when simulating with no branches', async () => {
    const user = userEvent.setup();
    renderField([], vi.fn());
    await user.click(screen.getByRole('switch', { name: 'TOGGLE' }));
    fireEvent.click(screen.getByRole('button', { name: 'RUN' }));

    expect(screen.getByText('NO_BRANCHES')).toBeTruthy();
  });
});
