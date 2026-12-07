/**
 * Unit Tests — Configuration Components + CardSkeleton
 *
 * Tests for FieldsDropdown (v1 ordered-fields API), SortDropdown,
 * ViewModeToggle and CardSkeleton. (The unvirtualized CardGrid was
 * deleted in the asset-card-system redesign — the grid engine lives in
 * cards/grid/ with its own suites.)
 */

import { describe, it, expect, vi, afterEach, beforeEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';
import type { ViewMode, SortField, SortDirection } from '@/stores/cardPreferencesStore';
import type { MetadataFieldId } from '../fields/registry';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

// dnd-kit mocks — jsdom cannot perform real pointer drags; capture the
// DndContext onDragEnd handler and invoke it directly (same approach as
// the schema-builder suites).

let capturedOnDragEnd: ((e: unknown) => void) | undefined;

vi.mock('@dnd-kit/core', () => ({
  DndContext: ({
    children,
    onDragEnd,
  }: {
    children: React.ReactNode;
    onDragEnd?: (e: unknown) => void;
  }) => {
    capturedOnDragEnd = onDragEnd;
    return <>{children}</>;
  },
  closestCenter: vi.fn(),
  KeyboardSensor: vi.fn(),
  PointerSensor: vi.fn(),
  useSensor: vi.fn(),
  useSensors: vi.fn(() => []),
}));

vi.mock('@dnd-kit/modifiers', () => ({
  restrictToVerticalAxis: {},
  restrictToParentElement: {},
}));

vi.mock('@dnd-kit/sortable', () => ({
  SortableContext: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  verticalListSortingStrategy: {},
  sortableKeyboardCoordinates: vi.fn(),
  useSortable: () => ({
    attributes: {},
    listeners: {},
    setNodeRef: vi.fn(),
    transform: null,
    transition: undefined,
    isDragging: false,
  }),
}));

let mockViewMode: ViewMode = 'grid';
let mockSortField: SortField = 'name';
let mockSortDirection: SortDirection = 'asc';
let mockAssetFields: MetadataFieldId[] = [
  'filename',
  'fileType',
  'fileSize',
  'dimensions',
  'dateCreated',
  'tags',
];

const mockActions = {
  setViewMode: vi.fn((mode: ViewMode) => {
    mockViewMode = mode;
  }),
  setSortField: vi.fn((field: SortField) => {
    mockSortField = field;
  }),
  toggleSortDirection: vi.fn(() => {
    mockSortDirection = mockSortDirection === 'asc' ? 'desc' : 'asc';
  }),
  setFieldVisible: vi.fn((_cardType: string, id: MetadataFieldId, visible: boolean) => {
    mockAssetFields = visible ? [...mockAssetFields, id] : mockAssetFields.filter((f) => f !== id);
  }),
  moveField: vi.fn(),
  setFields: vi.fn(),
  resetFields: vi.fn(),
};

vi.mock('@/stores/cardPreferencesStore', () => ({
  useViewMode: () => mockViewMode,
  useSortField: () => mockSortField,
  useSortDirection: () => mockSortDirection,
  useAssetFields: () => mockAssetFields,
  useCardPreferencesActions: () => mockActions,
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  mockViewMode = 'grid';
  mockSortField = 'name';
  mockSortDirection = 'asc';
  mockAssetFields = ['filename', 'fileType', 'fileSize', 'dimensions', 'dateCreated', 'tags'];
});

// ViewModeToggle

describe('ViewModeToggle', () => {
  let ViewModeToggle: typeof import('../ViewModeToggle').ViewModeToggle;

  beforeEach(async () => {
    const mod = await import('../ViewModeToggle');
    ViewModeToggle = mod.ViewModeToggle;
  });

  it('renders all 4 modes by default', () => {
    render(<ViewModeToggle />);
    expect(screen.getByTestId('view-mode-grid')).toBeTruthy();
    expect(screen.getByTestId('view-mode-grid-compact')).toBeTruthy();
    expect(screen.getByTestId('view-mode-list')).toBeTruthy();
    expect(screen.getByTestId('view-mode-table')).toBeTruthy();
  });

  it('respects availableModes prop', () => {
    render(<ViewModeToggle availableModes={['grid', 'list']} />);
    expect(screen.getByTestId('view-mode-grid')).toBeTruthy();
    expect(screen.getByTestId('view-mode-list')).toBeTruthy();
    expect(screen.queryByTestId('view-mode-grid-compact')).toBeNull();
    expect(screen.queryByTestId('view-mode-table')).toBeNull();
  });

  it('calls setViewMode on selection', () => {
    render(<ViewModeToggle />);
    fireEvent.click(screen.getByTestId('view-mode-list'));
    expect(mockActions.setViewMode).toHaveBeenCalledWith('list');
  });

  it('marks current mode as selected', () => {
    mockViewMode = 'table';
    render(<ViewModeToggle />);
    const tableBtn = screen.getByTestId('view-mode-table');
    expect(tableBtn.getAttribute('aria-pressed')).toBe('true');
  });
});

// CardSkeleton

describe('CardSkeleton', () => {
  let CardSkeleton: typeof import('../CardSkeleton').CardSkeleton;

  beforeEach(async () => {
    const mod = await import('../CardSkeleton');
    CardSkeleton = mod.CardSkeleton;
  });

  const variants = [
    'asset',
    'compact-asset',
    'collection',
    'compact-collection',
    'entity',
    'compact-entity',
  ] as const;

  it.each(variants)('renders %s variant', (variant) => {
    render(<CardSkeleton variant={variant} />);
    expect(screen.getByTestId(`card-skeleton-${variant}`)).toBeTruthy();
  });

  it('renders correct count of skeletons', () => {
    render(<CardSkeleton variant="asset" count={4} />);
    const skeletons = screen.getAllByTestId('card-skeleton-asset');
    expect(skeletons.length).toBe(4);
  });

  it('defaults to count of 1', () => {
    render(<CardSkeleton variant="collection" />);
    const skeletons = screen.getAllByTestId('card-skeleton-collection');
    expect(skeletons.length).toBe(1);
  });

  it('uses Skeleton primitive for pulse animation', () => {
    const { container } = render(<CardSkeleton variant="asset" />);
    const pulseElements = container.querySelectorAll('.animate-pulse');
    expect(pulseElements.length).toBeGreaterThan(0);
  });
});

// FieldsDropdown (v1 ordered-fields API)

describe('FieldsDropdown', () => {
  let FieldsDropdown: typeof import('../FieldsDropdown').FieldsDropdown;

  beforeEach(async () => {
    const mod = await import('../FieldsDropdown');
    FieldsDropdown = mod.FieldsDropdown;
  });

  it('renders trigger button', () => {
    render(<FieldsDropdown />);
    expect(screen.getByTestId('fields-dropdown-trigger')).toBeTruthy();
  });

  it('opens the panel with visible fields (in order) then hidden fields', () => {
    render(<FieldsDropdown />);
    fireEvent.click(screen.getByTestId('fields-dropdown-trigger'));
    expect(screen.getByTestId('fields-dropdown-panel')).toBeTruthy();
    // A visible field row exposes a drag handle…
    expect(screen.getByTestId('field-drag-fileType')).toBeTruthy();
    // …a hidden field row does not.
    expect(screen.getByTestId('field-row-duration')).toBeTruthy();
    expect(screen.queryByTestId('field-drag-duration')).toBeNull();
  });

  it('moveField is wired to drag-and-drop (arrayMove semantics)', () => {
    render(<FieldsDropdown />);
    fireEvent.click(screen.getByTestId('fields-dropdown-trigger'));
    expect(capturedOnDragEnd).toBeDefined();

    // Drag fileType over filename (index 0).
    capturedOnDragEnd?.({ active: { id: 'fileType' }, over: { id: 'filename' } });
    expect(mockActions.moveField).toHaveBeenCalledWith('asset', 'fileType', 0);

    // No-op when dropped on itself or outside the list.
    mockActions.moveField.mockClear();
    capturedOnDragEnd?.({ active: { id: 'fileType' }, over: { id: 'fileType' } });
    capturedOnDragEnd?.({ active: { id: 'fileType' }, over: null });
    expect(mockActions.moveField).not.toHaveBeenCalled();
  });

  it('reset restores the default field set', () => {
    render(<FieldsDropdown />);
    fireEvent.click(screen.getByTestId('fields-dropdown-trigger'));
    fireEvent.click(screen.getByTestId('fields-reset'));
    expect(mockActions.resetFields).toHaveBeenCalledWith('asset');
  });
});

// SortDropdown

describe('SortDropdown', () => {
  let SortDropdown: typeof import('../SortDropdown').SortDropdown;

  beforeEach(async () => {
    const mod = await import('../SortDropdown');
    SortDropdown = mod.SortDropdown;
  });

  it('renders trigger button', () => {
    render(<SortDropdown />);
    expect(screen.getByTestId('sort-dropdown-trigger')).toBeTruthy();
  });

  it('controlled: reports changes through onChange and never writes the store', async () => {
    const onChange = vi.fn();
    render(
      <SortDropdown
        availableFields={['dateCreated', 'name']}
        value={{ field: 'dateCreated', direction: 'desc' }}
        onChange={onChange}
      />
    );
    fireEvent.click(screen.getByTestId('sort-dropdown-trigger'));
    fireEvent.click(await screen.findByTestId('sort-field-name'));
    expect(onChange).toHaveBeenCalledWith({ field: 'name', direction: 'desc' });

    fireEvent.click(screen.getByTestId('sort-dropdown-trigger'));
    fireEvent.click(await screen.findByTestId('sort-direction-toggle'));
    expect(onChange).toHaveBeenLastCalledWith({ field: 'dateCreated', direction: 'asc' });

    expect(mockActions.setSortField).not.toHaveBeenCalled();
    expect(mockActions.toggleSortDirection).not.toHaveBeenCalled();
  });

  it('controlled: offers only the available fields', async () => {
    render(
      <SortDropdown
        availableFields={['dateCreated', 'dateModified']}
        value={{ field: 'dateCreated', direction: 'desc' }}
        onChange={vi.fn()}
      />
    );
    fireEvent.click(screen.getByTestId('sort-dropdown-trigger'));
    expect(await screen.findByTestId('sort-field-dateModified')).toBeTruthy();
    expect(screen.queryByTestId('sort-field-name')).toBeNull();
  });
});
