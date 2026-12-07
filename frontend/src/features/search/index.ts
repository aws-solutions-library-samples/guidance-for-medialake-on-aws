/**
 * Search Feature - Public Exports
 *
 * This module exports all public components, hooks, and types
 * for the search feature.
 */

// Components
export { ConfidenceFilter } from './components';
export type { ConfidenceFilterProps } from './components/ConfidenceFilter';
export { SearchFacetPanel, SearchSortMenu, buildSortOptions, isSortAllowed } from './components';
export type { SearchFacetPanelProps, SearchSortMenuProps, SortOption } from './components';
export {
  SearchFilterChips,
  SearchProfileSelector,
  SaveSearchButton,
  SearchSuggestionMenu,
  parseCommandToken,
  matchCommands,
  fieldLabel,
  facetLabel,
} from './components';
export type {
  SearchFilterChipsProps,
  SearchProfileSelectorProps,
  SaveSearchButtonProps,
  SearchSuggestionMenuProps,
} from './components';

// API Hooks
export {
  searchKeys,
  useContentSearch,
  useSearchCapabilities,
  useSelectableSearchProfiles,
  buildContentSearchBody,
} from './api';
export type { ContentSearchBody } from './api';

// Hooks
export { useSearchFeature } from './hooks';
export { useSearchSuggestions } from './hooks/useSearchSuggestions';
export { useValueTokens } from './hooks/useValueTokens';
export type { UseValueTokensArgs, UseValueTokensResult } from './hooks/useValueTokens';

// Inline `@` value tokens (pure — grammar, resolution and compilation)
export {
  VALUE_TOKEN_SIGIL,
  compileValueTokens,
  detectActiveValueToken,
  fieldTokenName,
  parseValueToken,
  replaceActiveToken,
  resolveBareValue,
  resolveFieldName,
  scanValueTokens,
  serializeValueToken,
  writeFieldPrefix,
} from './tokens';
export type {
  ActiveValueToken,
  CompiledTokens,
  FieldNaming,
  RawValueToken,
  TokenResolver,
  ValueTokenParts,
} from './tokens';
export { fetchValueSuggestions, valueSuggestionKeys } from './api/valueSuggestions';
export type { ValueSuggestionGroup, ValueSuggestions } from './api/valueSuggestions';

// Suggestion composition (pure — ranking rules, testable without rendering)
export {
  buildSuggestions,
  flattenSections,
  recentRows,
  completionRows,
  commandRows,
  valueRows,
  facetFieldRows,
  aggregateHistory,
  SECTION_LIMIT,
  TOTAL_LIMIT,
} from './suggestions';
export type { SuggestionRow, SuggestionSection, SuggestionKind } from './suggestions';

// Zero-result recovery (pure — which options apply, and their order)
export { buildZeroState, relaxToAny, splitQueryTerms, userVisibleExplanations } from './zero-state';
export type { ZeroStateModel, ZeroStateAction } from './zero-state';

// Store
export {
  useSearchQuery,
  useSearchFilters,
  useSearchPageSize,
  useFocusedFacetField,
  useFiltersModalOpen,
  getSelectedProfileId,
  useSelectedProfileId,
  useSearchActions,
} from './store';

// Context

// Types
export type {
  DocumentKind,
  ContentSearchItem,
  AssetSearchItem,
  MomentSearchItem,
  MomentContributor,
  SearchFilters,
  SearchSortOrder,
  SearchSort,
  SearchFacetControl,
  SearchFacetBucket,
  SearchFacetRange,
  SearchFacet,
  SearchFacets,
  SearchPagination,
  SearchCounts,
  SearchMergeReport,
  SearchCapabilities,
  SearchInlineCommand,
  SelectableSearchProfile,
  SearchResponse,
  SearchPlan,
  SearchPlanChannel,
  SearchState,
  SearchActions,
  ConfidenceLevel,
} from './types';
export { MOMENT_KINDS, isMomentItem } from './types';
