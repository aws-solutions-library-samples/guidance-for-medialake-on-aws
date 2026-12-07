/**
 * DashboardGrid Integration Tests
 *
 * Verifies:
 * - View mode renders widgets from the active dashboard (no draft required)
 * - Edit mode renders from the draft
 * - Filter slot renders in view mode
 * - Drag/resize disabled in view mode
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Mocks

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      if (opts?.defaultValue) return opts.defaultValue as string;
      return key;
    },
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(),
}));

vi.mock('@/authorization', () => ({
  useCollectionPermissions: () => ({ canCreate: false }),
}));

// Mock react-grid-layout to inspect props
const mockRGL = vi.fn();
vi.mock('react-grid-layout', () => ({
  ResponsiveGridLayout: (props: Record<string, unknown>) => {
    mockRGL(props);
    return <div data-testid="rgl">{props.children as React.ReactNode}</div>;
  },
  useContainerWidth: () => ({ width: 1200, containerRef: { current: null }, mounted: true }),
  verticalCompactor: vi.fn(),
}));

vi.mock('react-grid-layout/css/styles.css', () => ({}));

// Widget components — render stubs to verify they're rendered
vi.mock('../components/widgets/FavoritesWidget', () => ({
  FavoritesWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-favorites-${widgetId}`}>Favorites</div>
  ),
}));
vi.mock('../components/widgets/SharedCollectionsWidget', () => ({
  SharedCollectionsWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-shared-collections-${widgetId}`}>Shared</div>
  ),
}));
vi.mock('../components/widgets/MyCollectionsWidget', () => ({
  MyCollectionsWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-my-collections-${widgetId}`}>My Collections</div>
  ),
}));
vi.mock('../components/widgets/RecentAssetsWidget', () => ({
  RecentAssetsWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-recent-assets-${widgetId}`}>Recent</div>
  ),
}));
vi.mock('../components/widgets/MyRecentAssetsWidget', () => ({
  MyRecentAssetsWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-my-recent-assets-${widgetId}`}>My Recent</div>
  ),
}));
vi.mock('../components/widgets/WorkflowStatusWidget', () => ({
  WorkflowStatusWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-workflow-status-${widgetId}`}>Workflow</div>
  ),
}));
vi.mock('../components/widgets/MyReviewsWidget', () => ({
  MyReviewsWidget: ({ widgetId }: { widgetId: string }) => (
    <div data-testid={`widget-my-reviews-${widgetId}`}>My Reviews</div>
  ),
}));

vi.mock('../components/ExpandedWidgetModal', () => ({
  ExpandedWidgetModal: () => null,
}));
vi.mock('../components/WidgetNoAccess', () => ({
  WidgetNoAccess: () => <div>No Access</div>,
}));
vi.mock('@/shared/components/errors/FeatureErrorBoundary', () => ({
  FeatureErrorBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/shared/utils/iconMap', () => ({
  DynamicIcon: () => <span data-testid="icon" />,
}));

// WidgetContainer stub that renders title, children, and a remove control
// when onRemove is provided (mirrors the real header behavior).
vi.mock('../components/WidgetContainer', () => ({
  WidgetContainer: ({
    title,
    children,
    filterSlot,
    onRemove,
    isDraggable,
  }: {
    title: string;
    children: React.ReactNode;
    filterSlot?: React.ReactNode;
    onRemove?: () => void;
    isDraggable?: boolean;
  }) => (
    <div data-testid={`container-${title}`} data-draggable={isDraggable ? 'true' : 'false'}>
      <span data-testid="widget-title">{title}</span>
      {onRemove && (
        <button type="button" data-testid="remove-widget" onClick={onRemove}>
          Remove
        </button>
      )}
      {filterSlot && <div data-testid="filter-slot">{filterSlot}</div>}
      {children}
    </div>
  ),
}));

// WidgetFilterSlot stub
vi.mock('../components/WidgetFilterSlot', () => ({
  WidgetFilterSlot: ({ filterSchema }: { filterSchema: Record<string, unknown> }) => (
    <div data-testid="widget-filter-slot">{Object.keys(filterSchema).join(',')}</div>
  ),
}));

// Store mocks
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockDraft = vi.fn((): any => null);
const mockIsEditMode = vi.fn(() => false);

vi.mock('../store/dashboardStore', () => ({
  useDashboardActions: () => ({
    updateLayouts: vi.fn(),
    removeWidgetFromDraft: vi.fn(),
    setExpandedWidget: vi.fn(),
    setWidgetFilter: vi.fn(),
    updateDraftWidgets: vi.fn(),
  }),
  useExpandedWidgetId: () => null,
  useIsEditMode: () => mockIsEditMode(),
  useWidgetFilters: () => ({}),
  useDraft: () => mockDraft(),
  WIDGET_DEFINITIONS: {
    favorites: {
      type: 'favorites',
      title: 'Favorites',
      icon: 'heroicons:heart',
      defaultSize: { w: 6, h: 4 },
      minSize: { w: 3, h: 2 },
      maxSize: { w: 12, h: 8 },
    },
    'shared-collections': {
      type: 'shared-collections',
      title: 'Shared with Me',
      icon: 'heroicons:user-group',
      defaultSize: { w: 6, h: 4 },
      minSize: { w: 3, h: 2 },
      maxSize: { w: 12, h: 8 },
    },
    'my-collections': {
      type: 'my-collections',
      title: 'My Collections',
      icon: 'heroicons:folder',
      defaultSize: { w: 6, h: 4 },
      minSize: { w: 3, h: 2 },
      maxSize: { w: 12, h: 8 },
    },
    'recent-assets': {
      type: 'recent-assets',
      title: 'Recent Assets',
      icon: 'heroicons:clock',
      defaultSize: { w: 12, h: 4 },
      minSize: { w: 4, h: 2 },
      maxSize: { w: 12, h: 8 },
    },
    'my-recent-assets': {
      type: 'my-recent-assets',
      title: 'My Recent Assets',
      icon: 'heroicons:eye',
      defaultSize: { w: 6, h: 4 },
      minSize: { w: 3, h: 2 },
      maxSize: { w: 12, h: 8 },
    },
    'workflow-status': {
      type: 'workflow-status',
      title: 'Workflow Status',
      icon: 'heroicons:activity',
      defaultSize: { w: 6, h: 4 },
      minSize: { w: 4, h: 2 },
      maxSize: { w: 12, h: 6 },
    },
  },
}));

// API mocks
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockActiveDashboard = vi.fn((): any => undefined);
// eslint-disable-next-line @typescript-eslint/no-explicit-any
const mockDefinitions = vi.fn((): any => undefined);

vi.mock('../api', () => ({
  useWidgetDefinitions: () => ({ data: mockDefinitions() }),
  useActiveDashboard: () => ({ data: mockActiveDashboard() }),
}));

vi.mock('../hooks/useWidgetFilterPersistence', () => ({
  useWidgetFilterPersistence: () => ({ saveWidgetFilter: vi.fn() }),
  getPersistedWidgetFilters: (widget: { config?: Record<string, unknown> }) =>
    (widget.config?.filters as Record<string, unknown>) ?? {},
}));

vi.mock('../utils/normalizeFilterSchema', () => ({
  normalizeFilterSchema: (schema: Record<string, unknown>) => {
    if (schema.type === 'object' && schema.properties) return schema.properties;
    return schema;
  },
}));

// Imports (after mocks)

import { DashboardGrid } from '../components/DashboardGrid';

// Helpers

function createWrapper() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>;
  };
}

// Tests

describe('DashboardGrid — view mode rendering (Comment 1)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockIsEditMode.mockReturnValue(false);
    mockDraft.mockReturnValue(null);
    mockDefinitions.mockReturnValue([
      {
        type: 'favorites',
        title: 'Favorites',
        filterSchema: {},
      },
      {
        type: 'recent-assets',
        title: 'Recent Assets',
        filterSchema: {
          type: 'object',
          properties: { assetType: { type: 'string', enum: ['video', 'image'] } },
        },
      },
      {
        type: 'workflow-status',
        title: 'Workflow Status',
        filterSchema: {
          type: 'object',
          properties: {
            status: { type: 'array', items: { type: 'string', enum: ['running', 'failed'] } },
          },
        },
      },
    ]);
  });

  it('renders widgets from activeDashboard when no draft is present', () => {
    mockActiveDashboard.mockReturnValue({
      dashboardId: 'dash-1',
      name: 'My Dashboard',
      widgets: [
        { id: 'w-fav', type: 'favorites' },
        { id: 'w-recent', type: 'recent-assets' },
      ],
      layouts: {
        lg: [
          { i: 'w-fav', x: 0, y: 0, w: 6, h: 4 },
          { i: 'w-recent', x: 6, y: 0, w: 6, h: 4 },
        ],
        md: [
          { i: 'w-fav', x: 0, y: 0, w: 6, h: 4 },
          { i: 'w-recent', x: 0, y: 4, w: 6, h: 4 },
        ],
        sm: [
          { i: 'w-fav', x: 0, y: 0, w: 1, h: 4 },
          { i: 'w-recent', x: 0, y: 4, w: 1, h: 4 },
        ],
      },
      source: 'user',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: true },
      governingUpdate: null,
    });

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('widget-favorites-w-fav')).toBeInTheDocument();
    expect(screen.getByTestId('widget-recent-assets-w-recent')).toBeInTheDocument();
  });

  it('renders filter slot for widgets with filterSchema in view mode', () => {
    mockActiveDashboard.mockReturnValue({
      dashboardId: 'dash-1',
      name: 'My Dashboard',
      widgets: [{ id: 'w-recent', type: 'recent-assets' }],
      layouts: {
        lg: [{ i: 'w-recent', x: 0, y: 0, w: 12, h: 4 }],
        md: [{ i: 'w-recent', x: 0, y: 0, w: 6, h: 4 }],
        sm: [{ i: 'w-recent', x: 0, y: 0, w: 1, h: 4 }],
      },
      source: 'user',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: true },
      governingUpdate: null,
    });

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('filter-slot')).toBeInTheDocument();
    expect(screen.getByTestId('widget-filter-slot')).toHaveTextContent('assetType');
  });

  it('disables drag and resize in view mode', () => {
    mockActiveDashboard.mockReturnValue({
      dashboardId: 'dash-1',
      name: 'My Dashboard',
      widgets: [{ id: 'w-fav', type: 'favorites' }],
      layouts: {
        lg: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
        md: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
        sm: [{ i: 'w-fav', x: 0, y: 0, w: 1, h: 4 }],
      },
      source: 'user',
      version: 1,
      isDefault: true,
      enforcement: { allowUserCustomization: true },
      governingUpdate: null,
    });

    render(<DashboardGrid />, { wrapper: createWrapper() });

    const lastCall = mockRGL.mock.calls[mockRGL.mock.calls.length - 1][0];
    expect(lastCall.dragConfig.enabled).toBe(false);
    expect(lastCall.resizeConfig.enabled).toBe(false);
  });

  it('enables drag and resize in edit mode', () => {
    mockIsEditMode.mockReturnValue(true);
    mockDraft.mockReturnValue({
      dashboardId: 'dash-1',
      widgets: [{ id: 'w-fav', type: 'favorites' }],
      layouts: {
        lg: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
        md: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
        sm: [{ i: 'w-fav', x: 0, y: 0, w: 1, h: 4 }],
      },
      version: 1,
    });
    mockActiveDashboard.mockReturnValue(null);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    const lastCall = mockRGL.mock.calls[mockRGL.mock.calls.length - 1][0];
    expect(lastCall.dragConfig.enabled).toBe(true);
    expect(lastCall.resizeConfig.enabled).toBe(true);
  });

  it('renders nothing when both draft and activeDashboard are absent', () => {
    mockActiveDashboard.mockReturnValue(undefined);
    mockDraft.mockReturnValue(null);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.queryByTestId('widget-favorites-w-fav')).not.toBeInTheDocument();
  });
});

describe('DashboardGrid — remove controls and drag affordance gated by edit mode (Comment 2)', () => {
  const viewModeDashboard = {
    dashboardId: 'dash-1',
    name: 'My Dashboard',
    widgets: [{ id: 'w-fav', type: 'favorites' }],
    layouts: {
      lg: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
      md: [{ i: 'w-fav', x: 0, y: 0, w: 6, h: 4 }],
      sm: [{ i: 'w-fav', x: 0, y: 0, w: 1, h: 4 }],
    },
    source: 'user',
    version: 1,
    isDefault: true,
    enforcement: { allowUserCustomization: true },
    governingUpdate: null,
  };

  beforeEach(() => {
    vi.clearAllMocks();
    mockDefinitions.mockReturnValue([{ type: 'favorites', title: 'Favorites', filterSchema: {} }]);
  });

  it('does not render remove controls in view mode', () => {
    mockIsEditMode.mockReturnValue(false);
    mockDraft.mockReturnValue(null);
    mockActiveDashboard.mockReturnValue(viewModeDashboard);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('widget-favorites-w-fav')).toBeInTheDocument();
    expect(screen.queryByTestId('remove-widget')).not.toBeInTheDocument();
  });

  it('renders remove controls in edit mode', () => {
    mockIsEditMode.mockReturnValue(true);
    mockDraft.mockReturnValue({
      dashboardId: 'dash-1',
      widgets: [{ id: 'w-fav', type: 'favorites' }],
      layouts: viewModeDashboard.layouts,
      version: 1,
    });
    mockActiveDashboard.mockReturnValue(null);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('remove-widget')).toBeInTheDocument();
  });

  it('disables the header drag affordance in view mode', () => {
    mockIsEditMode.mockReturnValue(false);
    mockDraft.mockReturnValue(null);
    mockActiveDashboard.mockReturnValue(viewModeDashboard);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('container-Favorites')).toHaveAttribute('data-draggable', 'false');
  });

  it('enables the header drag affordance in edit mode', () => {
    mockIsEditMode.mockReturnValue(true);
    mockDraft.mockReturnValue({
      dashboardId: 'dash-1',
      widgets: [{ id: 'w-fav', type: 'favorites' }],
      layouts: viewModeDashboard.layouts,
      version: 1,
    });
    mockActiveDashboard.mockReturnValue(null);

    render(<DashboardGrid />, { wrapper: createWrapper() });

    expect(screen.getByTestId('container-Favorites')).toHaveAttribute('data-draggable', 'true');
  });
});
