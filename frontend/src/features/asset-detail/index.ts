/**
 * Asset Detail Feature - Public API
 *
 * This is the main entry point for the asset-detail feature.
 * Only exports that should be used by other features are exposed here.
 */

// Components
export {
  // Panels
  ResizablePanel,
  LeftMetadataPanel,
  RightMetadataPanel,
  MetadataSection,
  MetadataField,
  EditableField,
  MobilePanelToggle,
  // Players
  PlayerContainer,
  // Metadata
  TechnicalMetadata,
  AIMetadata,
  TranscriptView,
  ObjectTags,
  TagsEditor,
  CustomFields,
  // Header
  AssetDetailHeader,
  Breadcrumb,
  HistoryDropdown,
  AssetNavigation,
  HeaderActions,
  // Layout
  AssetDetailLayout,
  // Page
  AssetDetailPage,
  AssetDetailError,
  // Overlays
  KeyboardShortcutsOverlay,
} from './components';

// Types
export type {
  Asset,
  AssetType,
  AssetPermissions,
  NavigationContext,
  ViewHistoryItem,
} from './types';

export type {
  TechnicalMetadata as TechnicalMetadataType,
  AIMetadata as AIMetadataType,
  TranscriptSegment,
  DetectedObject,
  SceneDescription,
  EditableMetadata,
  AssetMetadata,
} from './types';

export type { PlayerState, PlayerEvents, PlayerControls, PlayerProps } from './types';

// Right-panel tab domain
export {
  RIGHT_PANEL_TAB_IDS,
  DEFAULT_RIGHT_PANEL_TAB,
  isRightPanelTabId,
  normalizeRightPanelTab,
} from './constants';
export type { RightPanelTabId } from './constants';

// Store hooks
export {
  useLeftPanelOpen,
  useRightPanelOpen,
  useLeftPanelWidth,
  useRightPanelWidth,
  useActiveLeftTab,
  useActiveRightTab,
  usePlayerState,
  useViewHistory,
  useNavigationContext,
  useAssetDetailActions,
  PANEL_MIN_WIDTH,
  PANEL_MAX_WIDTH,
  PANEL_DEFAULT_WIDTH,
} from './store/assetDetailStore';

// API hooks
export { useAsset, prefetchAsset } from './api/queries';
export { assetDetailKeys } from './api/keys';

// Keyboard hooks
export { useAssetDetailKeyboard, KEYBOARD_SHORTCUTS } from './hooks';
export type {
  KeyboardShortcut,
  UseAssetDetailKeyboardOptions,
  UseAssetDetailKeyboardReturn,
} from './hooks';

// Responsive hooks
export { useResponsiveLayout, BREAKPOINTS, BREAKPOINT_ORDER } from './hooks';
export type {
  BreakpointSize,
  ResponsiveLayoutState,
  UseResponsiveLayoutOptions,
  UseResponsiveLayoutReturn,
} from './hooks';

// Utils
export {
  formatDuration,
  formatFileSize,
  formatDate,
  isFieldEditable,
  canPerformAction,
  parsePermissions,
  getPlayerForAssetType,
  hasDedicatedPlayer,
  getAssetTypeDisplayName,
  getAssetTypeFromMimeType,
} from './utils';
