import { useEffect, useMemo, useState } from 'react';
import { relevanceWindowEnd } from '@/features/search/windowEnd';
import { GraphTogetherStrip } from '@/features/search/graph';
import { createFileRoute, useLocation, useNavigate } from '@tanstack/react-router';
import { setLastSearchHref } from '@/features/search/lastSearchHref';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { clsx } from 'clsx';
import { useSearchHistory } from '@/features/me/api/searchStateHooks';
import { useSearchFeature } from '@/features/search/hooks';
import { useSearchTransitionOrigin } from '@/features/search/hooks/useCommittedSearchKey';
import { RAIL_TYPES, useSearchCapabilities } from '@/features/search/api';
import {
  useFocusedFacetField,
  useFiltersModalOpen,
  useSearchActions,
} from '@/features/search/store';
import {
  clearFacetRangeInUrl,
  searchUrlSchema,
  setFacetPresenceInUrl,
  setFacetRangeInUrl,
  toggleFacetValueInUrl,
} from '@/features/search/url-state';
import {
  ContentResultList,
  SaveSearchButton,
  SearchFilterModal,
  SearchFilterChips,
  SearchSortMenu,
  SearchZeroState,
} from '@/features/search/components';
import { buildZeroState } from '@/features/search/zero-state';
import {
  compileEntityTokens,
  serializeEntityToken,
  type EntityTokenResolver,
} from '@/features/search/entityTokens';
import { entityIdForName, entityNameFor } from '@/features/search/entityNames';
import { useSelectedEntityNames } from '@/features/search/hooks/useSelectedEntityNames';
import {
  assetSearchReady,
  EntityRail,
  entityRailFilterValues,
  hasEntityRail,
  ResultSection,
  resolveScope,
  useEntityRail,
} from '@/features/search/lens';
import { distinctAssetCount } from '@/features/search/assetCount';
import { useEntityTypes } from '@/features/entities/api';
import { isMomentItem } from '@/features/search/types';
import { transformSearchResultToCardData } from '@/features/assets/utils/transformAsset';
import { AssetShowcase } from '@/shared/components/assets';
import { ResultsHeader } from '@/shared/components/assets/ResultsHeader';
import { AppearanceDropdown, FieldsDropdown } from '@/shared/components/cards';
import { CreateRuleFromSearchButton } from '@/features/collections/rules';
import { RelevanceSlider } from '@/features/search/components';
import {
  DEFAULT_RELEVANCE,
  gateByRelevance,
  isRelevanceGateActive,
  shouldFetchMore,
} from '@/features/search/relevance';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { Button } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { RequirePermission } from '@/authorization';
import { ApiError } from '@/shared/api';

/** `503 PROFILE_UNAVAILABLE`: a setup state (no published profile), not a failed query. */
function isProfileUnavailable(error: unknown): boolean {
  if (ApiError.isApiError(error)) {
    return error.status === 503 || String(error.code) === 'PROFILE_UNAVAILABLE';
  }
  return (error as { response?: { status?: number } } | null)?.response?.status === 503;
}

export const Route = createFileRoute('/_layout/search')({
  validateSearch: searchUrlSchema,
  component: SearchPage,
});

function SearchPage() {
  const urlState = Route.useSearch();
  const navigate = useNavigate({ from: Route.fullPath });
  const { q, f: facetValues, r: facetRanges, p: facetPresence } = urlState;
  const { t } = useI18n(['search', 'common']);

  // Remembered for the asset page's "Search Results" breadcrumb, which would otherwise
  // link to an empty `/search`.
  const href = useLocation({ select: (location) => location.href });
  useEffect(() => {
    setLastSearchHref(href);
  }, [href]);

  /**
   * Every filter interaction writes the ADDRESS, never the store.
   *
   * That is what makes browser back undo a facet click and a pasted link reproduce a
   * filtered search — the two things this page could not do while facet state lived only
   * in zustand. `replace: false` is deliberate: each narrowing step is a history entry the
   * user can step back through, which is the whole point.
   *
   * `undefined` removes a param rather than serializing an empty object, so "no filter"
   * and "filter cleared" are the same address and therefore the same query key.
   */
  const patchSearch = (patch: Record<string, unknown>) => {
    void navigate({ search: (prev) => ({ ...prev, ...patch }) });
  };

  const focusedFacetFieldId = useFocusedFacetField();
  const filtersModalOpen = useFiltersModalOpen();
  // Only transient UI state and the page-size preference remain store-owned; see
  // `useSearchFeature` for why the fetch path reads the address directly.
  const { setFocusedFacetField, setFiltersModalOpen } = useSearchActions();

  // Entity capabilities are needed to compile tokens, and the compiled tokens are needed
  // to build the request — so capabilities are read once here, ahead of the main hook,
  // keyed to the same profile choice it uses.
  const preCapabilities = useSearchCapabilities({ profileId: urlState.profileId });
  const entityCapabilitiesEarly = preCapabilities.data?.entities;
  const entityRailAvailable = hasEntityRail(preCapabilities.data);
  const entityTypes = useEntityTypes({ enabled: entityRailAvailable });
  const entityResolver = useMemo<EntityTokenResolver>(() => {
    const typeIds = new Set((entityTypes.data ?? []).map((t) => t.id));
    const scope = entityCapabilitiesEarly?.scopeTypes ?? [];
    const offeredIds = scope.length > 0 ? scope : [...typeIds];
    // Type names match without regard to case — `#Person:…` is `#person:…` — and resolve to
    // the tenant's id, which is what the request carries.
    const byLower = new Map(offeredIds.map((id) => [id.toLowerCase(), id]));
    const offered = { has: (name: string) => byLower.has(name.toLowerCase()) };
    const canonical = (name: string) => byLower.get(name.toLowerCase()) ?? name;
    return (parts, sigil) => {
      // `type:id` — the picker's canonical form: the id is authoritative, the type qualifies
      // it. `type` alone — a type, when the profile offers it. Same reading under `#` (the
      // entity rail) and `@` (a media selection); the sigil decides the side, not the shape.
      if (parts.type && parts.value) {
        if (!offered.has(parts.type)) return null;
        // `person:entity-…` is an id (deep links, the pivot). `person:"Hugo Lindqvist"` is
        // the NAME the picker wrote into the box; the cache the picker fed maps it back. An
        // unknown name stays literal text, exactly as any unresolvable token does.
        if (/^entity-[A-Za-z0-9-]+$/.test(parts.value)) {
          return { entityId: parts.value, label: entityNameFor(parts.value) ?? parts.value };
        }
        const id = entityIdForName(parts.value);
        return id ? { entityId: id, label: parts.value } : null;
      }
      const single = parts.type ?? parts.value ?? '';
      if (offered.has(single)) return { typeId: canonical(single), label: canonical(single) };
      // A bare `@mp4` is a FACET value, never an entity: that side of `@` belongs to the
      // facet grammar. A bare `#name` needs the picker to mint `#type:id`; until then it is
      // literal text — the rule that makes the sigil safe to type.
      void sigil;
      return null;
    };
  }, [entityTypes.data, entityCapabilitiesEarly?.scopeTypes]);
  const entityTokens = useMemo(
    () => compileEntityTokens({ text: urlState.q ?? '', resolve: entityResolver }),
    [urlState.q, entityResolver]
  );
  // A deep link can select an entity nothing on the page has named yet.
  useSelectedEntityNames([...entityTokens.selectedEntityIds, ...entityTokens.mediaEntityIds]);
  // Entity-field facets (the live filter) narrow the entity rail too: see entityRailFilterValues.
  const entityRailValues = entityRailFilterValues(urlState.f, entityTokens.entityValues);
  const entityTypeLabels = useMemo(
    () => Object.fromEntries((entityTypes.data ?? []).map((ty) => [ty.id, ty.displayName])),
    [entityTypes.data]
  );
  /*
    The state the asset rail actually searches with: `#` tokens stripped from `q` and their
    ASSET reading merged into the facet values — so an entity filter travels through the
    SAME machinery a facet click uses and works on every retrieval lane. The address keeps
    the tokens as typed; only the request sees the compiled form.
  */
  const effectiveUrlState = useMemo(() => {
    /*
      The entity SELECTION travels as `filters.entities`, not as facet
      values: whether and how it narrows media is the profile's `entities.assetCombination`
      and `entities.linkDepth`, enforced by the server — the client no longer decides.
    */
    const ids = entityTokens.mediaEntityIds;
    const typeIds = entityTokens.mediaTypeIds;
    const entities = ids.length || typeIds.length ? { ids, typeIds } : undefined;
    /*
      The asset rail asks for asset and segment kinds whenever the profile has an entity rail,
      through the request's `types`. Scope, not a filter: the route then does
      not dispatch the entity channel at all.

      It replaced a `content.documentKind` facet pin. That only worked while the profile
      happened to expose the field as a facet — a profile that did not answered
      `fieldNotExposedByProfile`, dropped the pin, and blended the rails — and every channel
      still ran. Seen live before that: `asset.entities` constrained the asset lane to zero
      rows while the entity lane, which has no such field, returned every entity.
    */
    const types = entityRailAvailable ? RAIL_TYPES.assets : undefined;
    return { ...urlState, q: entityTokens.query, types, entities };
  }, [urlState, entityTokens, entityRailAvailable]);

  // The asset rail's fetch gate. Resolved again in full below; this early read exists only to
  // gate the fetch — same inputs, same pure function, so the two cannot disagree. The gate
  // also waits for the inputs the request BODY depends on (capabilities → pinning; entity
  // catalog → `#` compilation): firing earlier sends a body that is about to change, and the
  // abandoned `POST /search` is paid in full server-side (seen live on every page load).
  const capabilitiesSettled = preCapabilities.status !== 'pending';
  const earlyScope = resolveScope({
    urlScope: urlState.scope,
    capabilities: preCapabilities.data,
    hasEntityTokens: entityTokens.hasEntityTokens,
    hasMediaTokens: entityTokens.hasMediaTokens,
  });
  const assetSearchEnabled = assetSearchReady({
    capabilitiesSettled,
    resolved: earlyScope,
    query: urlState.q ?? '',
    entityCatalogSettled: entityTypes.status !== 'pending',
  });
  // Waiting on the gate is LOADING, not "no results": otherwise the zero-results panel
  // flashes for the capabilities round-trip. The settled `entities` scope is a genuine
  // "no asset query", not a wait.
  const awaitingAssetInputs =
    !assetSearchEnabled && !(capabilitiesSettled && earlyScope.scope === 'entities');

  /*
    Scope telemetry, attached to the asset rail's impression. The
    transition is read from navigation state — set by every search entry point — and the scope
    from the same pure resolution that gates the fetch, so the two cannot disagree.
  */
  const transitionOrigin = useSearchTransitionOrigin();
  const scopeTelemetry = useMemo(
    () => ({
      scope: earlyScope.scope,
      scopeSource: earlyScope.source,
      transitionOrigin,
    }),
    [earlyScope.scope, earlyScope.source, transitionOrigin]
  );

  const {
    filters,
    sort,
    results,
    facets,
    sortable,
    counts,
    merge,
    searchPlan,
    targets,
    syntax,
    isLoading: assetQueryLoading,
    error,
    isFetchingNextPage,
    hasNextPage,
    fetchNextPage,
    resolvedProfileId,
    onResultClick,
  } = useSearchFeature(effectiveUrlState, { enabled: assetSearchEnabled, scopeTelemetry });
  const isLoading = assetQueryLoading || awaitingAssetInputs;

  /*
    Search scope (Concept C — replaces the entity lens).

    `#` tokens in the query are compiled here, once, into their two rail readings. The
    ASSET reading (`asset.entities` / `asset.entityTypes`) is applied as ordinary facet
    values on the asset rail — the SAME machinery a facet click uses — so an entity filter
    works on every retrieval lane with no lane-specific code. The ENTITY reading feeds the
    entity rail. The scope then decides which rails render: `all` shows both as sections
    (entities first), `assets` or `entities` shows one. A query that is only `#` tokens is
    entities whatever the pill says — the rule the reader watches happen.
  */
  const resolvedScope = resolveScope({
    urlScope: urlState.scope,
    capabilities: preCapabilities.data,
    hasEntityTokens: entityTokens.hasEntityTokens,
    hasMediaTokens: entityTokens.hasMediaTokens,
  });
  const showEntities = resolvedScope.entitiesAvailable;
  const scope = resolvedScope.scope;
  const wantsEntities = showEntities && scope !== 'assets';
  const wantsAssets = scope !== 'entities';
  // The entity rail's own query. Under `entities` it IS the page; under `all` it is the
  // first section — and its count decides whether that section renders at all.
  // A lone `#` compiles to "only entity tokens" with no type and no ids: the reader asked
  // for the entity view itself, so the rail lists every entity rather than waiting for text.
  const listAllEntities =
    entityTokens.hasEntityTokens &&
    entityTokens.query.trim() === '' &&
    Object.keys(entityTokens.entityValues).length === 0 &&
    entityTokens.selectedEntityIds.length === 0;
  const entityRail = useEntityRail({
    query: entityTokens.query,
    entityValues: entityRailValues,
    selectedEntityIds: entityTokens.selectedEntityIds,
    profileId: urlState.profileId,
    enabled: wantsEntities,
    listAll: listAllEntities,
  });
  const entityRailCount = entityRail.data?.length;
  // Which sections are folded. A reading posture, not a search: per session, not in the URL,
  // so a shared link opens both sections.
  const [collapsed, setCollapsed] = useState<{ entities: boolean; assets: boolean }>({
    entities: false,
    assets: false,
  });
  const toggleSection = (id: 'entities' | 'assets') =>
    setCollapsed((prev) => ({ ...prev, [id]: !prev[id] }));
  // Pivot from the strip: an entity card on the Assets lens narrows the asset rail to it,
  // written into the address as the canonical `#type:id` token so it is a chip, shareable
  // and undoable like any other narrowing.
  const filterByEntity = (entityId: string, label?: string) => {
    const hit = entityRail.data?.find((e) => e.id === entityId);
    const typeId = hit?.entityTypeId ?? 'entity';
    // The NAME goes in the address, as the picker writes it; the resolver maps it back.
    const name = label || hit?.name || entityNameFor(entityId);
    const token = serializeEntityToken({ type: typeId, value: name || entityId });
    const current = urlState.q ?? '';
    if (current.includes(token)) return;
    // Stay in the section view: the narrowed assets appear in the Assets section, and
    // the entity that did the narrowing is still visible above them.
    patchSearch({ q: `${current} ${token}`.trim() });
  };

  // Clearing a facet must also drop the facet-panel focus it was given by a slash
  // command, or the panel keeps a ring on a group with nothing selected.
  //
  // Skipped while the modal is OPEN: a field focused with nothing selected yet is the normal
  // state right after `@`-picking it or naming it with a slash command — the ring is what shows
  // which group to act on. Without this guard the clear fired on arrival (a fresh pick carries
  // no facet filters yet) and erased the focus in the same commit that opened the modal, so the
  // user landed on an unscoped list with no indication of the field they had just chosen.
  useEffect(() => {
    if (filtersModalOpen) return;
    if (!facetValues && !facetRanges && !facetPresence) setFocusedFacetField(null);
  }, [filtersModalOpen, facetValues, facetRanges, facetPresence, setFocusedFacetField]);

  // A slash command names a field but cannot apply a value on its own — it points at the
  // control that can. That control now lives in the modal, so focusing a field must open
  // the modal, or the command would land on a panel nobody can see.
  useEffect(() => {
    if (focusedFacetFieldId) setFiltersModalOpen(true);
  }, [focusedFacetFieldId, setFiltersModalOpen]);

  const isError = !!error;
  // Asked for and not delivered. Said on the results page as well as on the toggle,
  // because this is the moment the user is looking at results they believe are
  // semantic — the tooltip is only read before searching, if at all.
  const semanticNotApplied = Boolean(
    searchPlan?.semantic?.requested && !searchPlan?.semantic?.applied
  );

  // Semantic actually RAN — not merely requested. The relevance slider is gated on this
  // (see the note at its call site): a request that silently fell back to keyword must not
  // leave a score-threshold control on screen acting on BM25 numbers.
  const semanticApplied = searchPlan?.semantic?.applied === true;

  // Which list can render this profile's results.
  //
  // Driven by the profile's declared TARGETS, not by what page 1 happened to contain: a
  // query whose first page is all assets is still a moment-searching profile, and
  // switching layouts on the composition of a page would make the whole view jump as the
  // user types. `undefined` (capabilities still loading, or no profile) means asset-only,
  // which is the layout that degrades gracefully.
  const blended = targets?.includes('segments') ?? false;

  /*
    The relevance gate.

    Applied HERE rather than inside the list so one decision drives three things that must
    agree: which rows render, what the slider reports as hidden, and whether another page
    is worth fetching. Splitting them is how a list ends up claiming "12 hidden" while
    rendering an ungated set.

    Only meaningful under a relevance sort — under a date sort a score threshold would cut
    rows out of the middle of the order the user asked for, so the gate stands down and the
    control says so instead of silently doing nothing.
  */
  const relevanceOrdered = sort.field === 'relevance';
  const relevance = urlState.rel ?? DEFAULT_RELEVANCE;
  /*
    The gate needs BOTH facts, not just the sort.

    Hiding the slider on a keyword search (it has no interpretable scale — see its call site)
    left this gate running on whatever `rel` was still in the address. So a user who dragged
    the slider on a semantic search and then turned semantic off kept a score threshold
    filtering their rows, with the control that would undo it no longer on screen. Absent a
    semantic ordering the threshold is applied to BM25 magnitudes, which is not the quantity
    the fraction was chosen against.

    Gated on APPLIED rather than requested, so a semantic request that silently fell back to
    keyword stands the gate down too.
  */
  const relevanceGateActive = isRelevanceGateActive({ relevanceOrdered, semanticApplied });
  /*
    Only the kinds the asset rail renders — a DEFENCE, not the filter. The request is scoped by
    `types: [asset, segment]` once capabilities say the profile has an entity rail, so the
    server does not return entity documents; but a request sent before capabilities settle is
    unscoped, and an entity document reaching the grid has no `assetId`, is classed as a moment
    (`documentKind !== 'asset'`), fetches `assets/undefined` (a 403) and renders a broken card.
    Anything removed here is counted in telemetry as `railRowsRemoved`.
  */
  const railResults = useMemo(
    () =>
      results.filter((item) => item.documentKind === 'asset' || item.documentKind === 'segment'),
    [results]
  );
  const gate = useMemo(
    () => gateByRelevance(railResults, relevance, { ordered: relevanceGateActive }),
    [railResults, relevance, relevanceGateActive]
  );
  const gatedResults = gate.items;
  /*
    Whether to keep paging, decided by the gate and not by the virtualizer.

    The scores descend, so once the loaded tail falls below the cut-off every later page is
    below it too — fetching would run the most expensive read in the product for rows that
    are filtered straight back out. At the low end the gate is off and this is just
    `hasNextPage`, which is the "show everything and keep loading" behaviour.

    The virtualizer's sentinel cannot decide this: it fires on scroll position, and a gated
    list can be shorter than the viewport, so it would either never fire (stalling a list
    that should grow) or fire forever against pages that add nothing.
  */
  const canFetchMore = shouldFetchMore(Boolean(hasNextPage));

  // Canonical search-hit projection (shared with the assets transform module). Only
  // reached on the asset-only path — a moment has none of the fields a card renders.
  const cards = useMemo(
    () => gatedResults.filter((item) => !isMomentItem(item)).map(transformSearchResultToCardData),
    [gatedResults]
  );

  // Moments the asset-only layout cannot render.
  //
  // The card grid has no row shape for a time interval, so on that path they are
  // filtered out above. Counting them is what makes the drop VISIBLE: silently
  // discarding hits the API returned, paid for and ranked is indistinguishable from
  // the index not having them, and the only way a user could tell was to compare the
  // per-kind counts in the header against the rows on screen. This can only happen
  // when the resolved profile targets segments while capabilities have not loaded
  // yet — a narrow window, but one that used to be invisible.
  const droppedMoments = useMemo(
    () => (blended ? 0 : results.filter(isMomentItem).length),
    [blended, results]
  );

  /*
    Why a relevance list ENDS before the header's totals (seen on a test deployment: "2562 moments" over
    77 rows). A relevance search orders a bounded window — each source's top matches, fused,
    with at most N rows per asset — and the header counts every match. Ending the list there is
    deliberate; ending it silently made the totals look broken. Shown only once the last page
    is loaded and only when the window actually cut something off.
  */
  const windowEnd = useMemo(() => relevanceWindowEnd(searchPlan), [searchPlan]);
  const showWindowEnd =
    windowEnd !== null && !canFetchMore && !isFetchingNextPage && gatedResults.length > 0;

  // A profile that cannot serve queries is a SETUP state, not a failed query.
  // Telling the two apart matters: "something went wrong, try again" sends the user
  // to retry a request that will fail identically forever, while the real fix is an
  // operator publishing a profile.
  //
  // The API client throws `ApiError` with a TOP-LEVEL `status`; checking an axios-style
  // `error.response.status` never matched, so a tenant with no profile got the generic
  // "something went wrong, try again" instead of this explanation.
  const profileUnavailable = isError && isProfileUnavailable(error);

  /**
   * A settled search that returned nothing gets a recovery panel instead of the result list.
   *
   * Rendered by the ROUTE rather than passed into the lists, because both paths need the same
   * recovery and `AssetShowcase` is shared with browse pages where a search-specific panel
   * would be wrong — its own empty state is a browse-empty ("no assets yet"), a different claim.
   */
  const isEmptyResult = !isLoading && !isError && results.length === 0;
  /*
    Under `all`, an asset search with no hits must not replace the page when ENTITIES matched:
    the zero-results panel used to win, so `Astoria` (a location) rendered "No results" with the
    matching entity never shown. The sectioned view renders instead, its Assets section saying
    there are no assets.
  */
  const entitiesCarryThePage =
    scope === 'all' && wantsEntities && entityRail.isSuccess && (entityRail.data?.length ?? 0) > 0;
  // Fetched only when the panel needs it, so a search WITH results costs no extra request.
  // The 30s staleTime means it is usually already warm from the search bar's popup.
  const history = useSearchHistory(5, { enabled: isEmptyResult });
  const implicitOperator = (syntax as { implicitOperator?: unknown } | undefined)?.implicitOperator;
  const zeroState = useMemo(
    () =>
      buildZeroState({
        query: q ?? '',
        facetValues: facetValues ?? {},
        facetRanges: facetRanges ?? {},
        degradations: searchPlan?.degradations,
        implicitOperator: typeof implicitOperator === 'string' ? implicitOperator : undefined,
        hasHistory: (history.data?.length ?? 0) > 0,
      }),
    [q, facetValues, facetRanges, searchPlan?.degradations, implicitOperator, history.data]
  );

  return (
    <RequirePermission action="read" subject="Asset">
      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="Search" onReset={reset}>
            <div className="w-full h-full flex flex-col animate-fade-in">
              {/* Results header: per-kind counts (never a blended total) + the query. */}
              <ResultsHeader
                failed={isError}
                // No leading control any more: the scope is chosen in the search bar, beside
                // the query, before it runs. The header is summary and toolbar only.
                summaryNote={
                  // Under `all` with no entity match, the Entities section is not rendered,
                  // so this is where the reader learns that entities were searched. Under
                  // `entities`, say what is NOT on the page and where to change that.
                  wantsEntities && scope === 'all' && entityRail.isSuccess && !entityRailCount
                    ? t('SECTIONS.NO_ENTITY_MATCHES')
                    : scope === 'entities'
                      ? entityRail.isSuccess
                        ? t('SECTIONS.ENTITY_COUNT', { count: entityRailCount ?? 0 })
                        : t('COUNTS.PENDING')
                      : undefined
                }
                hideCounts={scope === 'entities'}
                actions={
                  // Right-aligned stack: the relevance slider on top, the action buttons
                  // beneath it. The outer container in SearchRationale is `flex-col
                  // items-end`, so these two children are the two right-aligned rows.
                  <>
                    {/* Relevance filtering only means something when scores do. A keyword
                        search ranks by BM25 over field boosts, where the score is a function
                        of term statistics rather than a similarity the user can reason about
                        as "more or less relevant" — so the slider is hidden rather than
                        offered as a control whose scale has no interpretation. Gated on the
                        same fact as the rationale: semantic actually applied. */}
                    {semanticApplied && (
                      <RelevanceSlider
                        value={relevance}
                        onChange={(next) =>
                          // Absent means the default, so the common case stays out of the URL.
                          patchSearch({ rel: next === DEFAULT_RELEVANCE ? undefined : next })
                        }
                        hidden={gate.applied ? gate.hidden : 0}
                        disabled={!relevanceOrdered}
                      />
                    )}
                    <div className="flex items-center gap-2">
                      {/* Saved with the RESOLVED profile, never the selected one:
                          `selectedProfileId` is `null` while following the tenant default,
                          and a saved search carrying `null` re-resolves later — the same
                          words under whatever lens is default then.

                          `resolvedProfileId` comes from CAPABILITIES, which load
                          independently of the query, so it is known before the first
                          result page. Reading only `searchPlan` persisted a null profile
                          whenever the user hit Save before the search settled — observed
                          against a live deployment, not hypothetical. */}
                      <SaveSearchButton
                        query={q ?? ''}
                        profileId={resolvedProfileId ?? searchPlan?.profile?.profileId}
                        facetValues={filters.facetValues ?? {}}
                        facetRanges={filters.facetRanges ?? {}}
                        facetPresence={filters.facetPresence ?? {}}
                      />
                      <CreateRuleFromSearchButton />
                      <FieldsDropdown />
                      <SearchSortMenu
                        sort={sort}
                        sortable={sortable}
                        onChange={(next) =>
                          patchSearch({
                            // Relevance/desc is the default the schema already implies, so it
                            // is expressed by ABSENCE — keeping it in the address would make
                            // the default state two different URLs.
                            sort: next.field === 'relevance' ? undefined : next.field,
                            order:
                              next.field === 'relevance' && next.order === 'desc'
                                ? undefined
                                : next.order,
                          })
                        }
                      />
                      {/* Card size, aspect ratio, thumbnail scale and the metadata toggle
                          apply to BOTH layouts — asset and moment cards read them from the
                          same card config. Only the view-mode row is asset-only, because the
                          blended surface has exactly one layout: one grid holding both kinds.
                          This used to hide the whole control on the blended path, which took
                          away four settings to suppress one. */}
                      <AppearanceDropdown showViewModes={!blended} />
                    </div>
                  </>
                }
                counts={counts}
                merge={merge}
                // GATED count, not the raw one. The summary falls back to this when the
                // per-kind aggregations cannot be trusted, and a raw count here would print
                // "25 results" over a gated list of 12 — the exact counts-contradict-rows
                // defect the summary was hardened against.
                rowCount={gatedResults.length}
                plan={searchPlan}
                // The WORDS only. Resolved entity tokens are chips under the title, exactly as
                // facet values are; titling "sunset #person:Wendt" showed the filter twice.
                query={entityTokens.query}
              />

              {/* Two or more entities selected: where they actually appear together. */}
              {new Set([...entityTokens.selectedEntityIds, ...entityTokens.mediaEntityIds]).size >=
                2 && (
                <GraphTogetherStrip
                  entityIds={[...entityTokens.selectedEntityIds, ...entityTokens.mediaEntityIds]}
                />
              )}

              {semanticNotApplied && (
                <p
                  role="status"
                  className="px-2 sm:px-3 md:px-4 text-sm text-warning"
                  data-testid="search-semantic-not-applied"
                >
                  {t('SEARCH_BAR.SEMANTIC_UNAVAILABLE')}
                </p>
              )}

              {/* What is actually narrowing the results, and one action to undo it. */}
              <SearchFilterChips
                facets={facets}
                facetValues={filters.facetValues ?? {}}
                facetRanges={filters.facetRanges ?? {}}
                facetPresence={filters.facetPresence ?? {}}
                onRemovePresence={(field) =>
                  patchSearch({ p: setFacetPresenceInUrl(facetPresence, field, null) })
                }
                onRemoveValue={(field, value) =>
                  patchSearch({ f: toggleFacetValueInUrl(facetValues, field, value) })
                }
                onRemoveRange={(field) =>
                  patchSearch({ r: clearFacetRangeInUrl(facetRanges, field) })
                }
                // The entity SELECTION, as its own kind of chip. Removing one
                // edits that token out of the query text, which is where the selection lives.
                entities={entityTokens.resolved}
                onRemoveEntity={(raw) =>
                  patchSearch({
                    q: (urlState.q ?? '').replace(raw, '').replace(/\s+/g, ' ').trim(),
                  })
                }
                entityAssetCombination={entityCapabilitiesEarly?.assetCombination}
                entityTypeLabels={entityTypeLabels}
                // "Clear all filters" drops the facets and the sort, and deliberately KEEPS
                // the query text and the profile: dropping the query would empty the results
                // page and read as a crash, and the profile is a lens, not a filter.
                onClearAll={() =>
                  patchSearch({
                    f: undefined,
                    r: undefined,
                    p: undefined,
                    sort: undefined,
                    order: undefined,
                  })
                }
                className="px-2 sm:px-3 md:px-4 pb-2"
              />

              {/* Elegant Divider */}
              <div
                className={clsx(
                  'h-px mb-4',
                  'bg-gradient-to-r from-transparent via-[var(--color-text)]/20 to-transparent'
                )}
                role="separator"
                aria-hidden="true"
              />

              {/* Body: dynamic (schema-flag-driven) facets + virtualized results. */}
              <div className="flex flex-1 min-h-0 w-full flex-col gap-4">
                {/* Filters used to be a left column here. They now live in the modal the
                    search-bar sliders button opens — rendered from this route because the
                    facets and the URL patchers are here, opened via the shared store flag.
                    The panel component and its handlers are unchanged; only the container
                    moved, and the results grid takes the full width the column used to share. */}
                <SearchFilterModal
                  isOpen={filtersModalOpen}
                  onClose={() => setFiltersModalOpen(false)}
                  facets={facets}
                  facetValues={filters.facetValues ?? {}}
                  facetRanges={filters.facetRanges ?? {}}
                  facetPresence={filters.facetPresence ?? {}}
                  onSetPresence={(field, mode) =>
                    patchSearch({ p: setFacetPresenceInUrl(facetPresence, field, mode) })
                  }
                  onToggleValue={(field, value) =>
                    patchSearch({ f: toggleFacetValueInUrl(facetValues, field, value) })
                  }
                  onSetRange={(field, range) =>
                    patchSearch({ r: setFacetRangeInUrl(facetRanges, field, range) })
                  }
                  focusedFieldId={focusedFacetFieldId}
                />

                <div className="min-w-0 flex-1 h-full animate-fade-in-up">
                  {isError ? (
                    <div className="surface-backdrop surface-noise border rounded-2xl p-8 text-center bg-[var(--surface-bg)] border-[var(--surface-border)]">
                      <p
                        className="text-lg text-danger"
                        data-testid={
                          profileUnavailable ? 'search-profile-unavailable' : 'search-error'
                        }
                      >
                        {profileUnavailable ? t('RESULTS.PROFILE_UNAVAILABLE') : t('RESULTS.ERROR')}
                      </p>
                    </div>
                  ) : isEmptyResult && wantsAssets && !entitiesCarryThePage ? (
                    /* One recovery panel for BOTH result layouts, so a zero-result search
                       reads the same whether the profile targets moments or only assets. */
                    <SearchZeroState
                      model={zeroState}
                      query={q ?? ''}
                      facets={facets}
                      facetValues={filters.facetValues ?? {}}
                      facetRanges={filters.facetRanges ?? {}}
                      onRemoveValue={(field, value) =>
                        patchSearch({ f: toggleFacetValueInUrl(facetValues, field, value) })
                      }
                      onRemoveRange={(field) =>
                        patchSearch({ r: clearFacetRangeInUrl(facetRanges, field) })
                      }
                      onClearFilters={() =>
                        patchSearch({ f: undefined, r: undefined, p: undefined })
                      }
                      // The relaxed query goes through the ADDRESS like any other search, so
                      // it is shareable, back-navigable and recorded in history exactly as if
                      // the user had typed the commas themselves.
                      onRelaxToAny={(relaxed) => patchSearch({ q: relaxed })}
                      // The bar is a global singleton in `TopBar`, outside this route, so
                      // there is no ref to hold. Its input carries a stable `id` that already
                      // exists for label association, which is a narrower seam than adding a
                      // store field to let one button focus one input.
                      onOpenRecent={() => document.getElementById('search-input')?.focus()}
                    />
                  ) : (
                    (() => {
                      /*
                        The asset rail, in whichever of its two layouts the profile uses. Built
                        once so the same element serves the plain `assets` scope and the Assets
                        SECTION under `all` — the two must be pixel-identical or the scope
                        pill would appear to change the grid, not just what is searched.
                      */
                      const assetBody = blended ? (
                        <ContentResultList
                          items={gatedResults}
                          isLoading={isLoading}
                          hasNextPage={canFetchMore}
                          isFetchingNextPage={isFetchingNextPage}
                          onLoadMore={() => fetchNextPage()}
                          onResultOpen={onResultClick}
                          emptyState={
                            <div className="surface-backdrop surface-noise border rounded-2xl p-8 text-center bg-[var(--surface-bg)] border-[var(--surface-border)]">
                              <p className="text-lg text-text-secondary">{t('NO_RESULTS')}</p>
                            </div>
                          }
                        />
                      ) : (
                        <>
                          {droppedMoments > 0 && (
                            <p
                              role="status"
                              className="pb-2 text-sm text-text-secondary"
                              data-testid="search-moments-not-shown"
                            >
                              {t('RESULTS.MOMENTS_NOT_SHOWN', { count: droppedMoments })}
                            </p>
                          )}
                          <AssetShowcase
                            assets={cards}
                            screenContext="search"
                            isLoading={isLoading}
                            hasNextPage={canFetchMore}
                            isFetchingNextPage={isFetchingNextPage}
                            onLoadMore={() => fetchNextPage()}
                            // Position comes from the SEARCH order, not the grid's rendered
                            // order: `AssetShowcase` re-sorts client-side, so its index would not
                            // match the positions the impression recorded and the two could not
                            // be joined. Later analysis owns interpreting a click whose rendered position
                            // differed.
                            //
                            // The card's `id` is the ASSET id (`transformSearchResultToCardData`
                            // maps `assetId` → `id`) while the impression is keyed by `docId`, so
                            // the row is found by `assetId` and reported by its own `docId`.
                            // Matching the two ids directly would miss every row and silently
                            // record position 0 for every click — worse than recording nothing,
                            // because it looks like data.
                            onAssetOpen={(asset) => {
                              const position = results.findIndex(
                                (item) => (item as { assetId?: string }).assetId === asset.id
                              );
                              if (position < 0) return;
                              const docId = (results[position] as { docId?: string }).docId;
                              if (docId) onResultClick(docId, position, 'asset');
                            }}
                          />
                        </>
                      );

                      const assetRail = (
                        <>
                          {assetBody}
                          {showWindowEnd && (
                            <p
                              role="status"
                              className="pt-4 pb-2 text-center text-sm text-text-secondary"
                              data-testid="search-window-end"
                            >
                              {windowEnd?.perAsset
                                ? t('RESULTS.WINDOW_END_GROUPED', {
                                    count: gatedResults.length,
                                    perAsset: windowEnd.perAsset,
                                  })
                                : t('RESULTS.WINDOW_END', { count: gatedResults.length })}
                            </p>
                          )}
                        </>
                      );

                      // `entities`: the entity grid IS the page.
                      if (scope === 'entities') {
                        // The reader EXPLICITLY chose Entities and then typed media text. The
                        // pill is not silently overridden; an empty grid offers the way out.
                        const offerAssets =
                          resolvedScope.source === 'url' &&
                          resolvedScope.selectable &&
                          entityTokens.query.trim() !== '' &&
                          !entityTokens.hasEntityTokens;
                        return (
                          <EntityRail
                            variant="grid"
                            query={entityTokens.query}
                            entityValues={entityRailValues}
                            selectedEntityIds={entityTokens.selectedEntityIds}
                            profileId={urlState.profileId}
                            listAll={listAllEntities}
                            emptyAction={
                              offerAssets ? (
                                <Button
                                  variant="secondary"
                                  size="sm"
                                  onPress={() => patchSearch({ scope: 'assets' })}
                                  data-testid="search-assets-instead"
                                >
                                  {t('LENS.SEARCH_ASSETS_INSTEAD')}
                                </Button>
                              ) : undefined
                            }
                          />
                        );
                      }
                      // `assets`, or a profile with no entity rail: just the grid. Clean.
                      if (!wantsEntities) return assetRail;

                      /*
                        `all`: two collapsible sections, entities FIRST — they are few and
                        precise, assets are many and fuzzy, and a reader scanning down should
                        meet the precise answer before the long one. The Entities section is
                        not rendered when nothing matched: the header's summary line says so,
                        and an empty section would be a heading over nothing. It is also not
                        rendered while the count is still unknown, so the page does not flash
                        a section that then vanishes.
                      */
                      const entityCount = entityRailCount ?? 0;
                      const showEntitySection = entityRail.isSuccess && entityCount > 0;
                      return (
                        <div className="space-y-6" data-testid="search-sections">
                          {showEntitySection && (
                            <ResultSection
                              id="entities"
                              title={t('SECTIONS.ENTITIES')}
                              count={entityCount}
                              isExpanded={!collapsed.entities}
                              onToggle={() => toggleSection('entities')}
                            >
                              <EntityRail
                                variant="grid"
                                query={entityTokens.query}
                                entityValues={entityRailValues}
                                selectedEntityIds={entityTokens.selectedEntityIds}
                                profileId={urlState.profileId}
                                onFilterByEntity={filterByEntity}
                                listAll={listAllEntities}
                              />
                            </ResultSection>
                          )}
                          {wantsAssets && (
                            <ResultSection
                              id="assets"
                              title={t('SECTIONS.ASSETS')}
                              // The per-kind count when the profile reports one; a
                              // provider-exclusive profile does not (a knowledge base returns
                              // neighbours, not aggregation buckets), so fall back to the rows
                              // on the page — the same substitution the header summary makes,
                              // so the two numbers cannot disagree.
                              count={distinctAssetCount(counts, gatedResults.length)}
                              isExpanded={!collapsed.assets}
                              onToggle={() => toggleSection('assets')}
                            >
                              {assetRail}
                            </ResultSection>
                          )}
                        </div>
                      );
                    })()
                  )}
                </div>
              </div>
            </div>
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </RequirePermission>
  );
}
