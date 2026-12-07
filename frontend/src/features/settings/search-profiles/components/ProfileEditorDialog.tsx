/**
 * Create / edit a Search Profile.
 *
 * Fields are chosen from the projection's ACTIVATED BINDINGS rather than typed
 * free-hand, and each option is labelled with its human name (`Asset Type`) with
 * the physical target shown alongside. That is deliberate: typing a field id by
 * hand is how a profile ends up bound to something the projection never had, and
 * the resulting empty facet is exactly the failure this feature exists to remove.
 *
 * The picker also filters by capability — a field only appears under "Searchable"
 * if it is bound for keyword search — so the form cannot express a profile the
 * publish gate would then reject.
 *
 * LAYOUT NOTE — the form was one flat column of fifteen controls in which three
 * unbounded switch lists (dozens of rows each) separated Name from Save, so the
 * dialog scrolled for screens and the mode chosen at the top was long out of
 * sight by the bottom. It is now grouped into named sections, each picker is a
 * bounded scroll region carrying its own count, and the footer is pinned.
 */

import { useDeferredValue, useMemo, useState, type ReactNode } from 'react';
import { AlertTriangle, Ban } from 'lucide-react';

import { useI18n } from '@/i18n';
import {
  Badge,
  Button,
  Dialog,
  Input,
  Select,
  SelectItem,
  Switch,
} from '@/shared/components/ui/primitives';
import { Segment, SegmentedGroup } from '@/shared/components/ui/primitives/SegmentedGroup';
import { logger } from '@/utils/logger';

import { useSearchProviders } from '@/features/settings/search-providers/api';

import { useBindableFields, useCreateSearchProfile, useUpdateSearchProfile } from '../api';
import {
  channelsWithKeywordSelection,
  deriveSearchMode,
  ENTITY_CHANNEL_PROJECTION,
  hasProviderChannel,
  keywordBindingsOf,
  semanticLanesExecutable,
  withEntityChannel,
  withProviderChannel,
  withVectorChannels,
} from '../model';
import { SEMANTIC_MODES } from '../types';
import type {
  CreateSearchProfileInput,
  FacetControl,
  SearchMode,
  RoutingMode,
  SearchProfile,
  SearchScopeValue,
} from '../types';

import { SemanticChannelsSection } from './SemanticChannelsSection';

interface FieldOption {
  id: string;
  name: string;
  physicalField: string | null;
  /**
   * The projection's mapping type for this field, which is what decides the facet
   * CONTROL. Carried on the option rather than re-derived at submit time, because the
   * catalog is the only thing that knows it.
   */
  mappingType: string | null;
  /**
   * False when Schema declares the field for this operation but no projection
   * revision has bound it yet. Such a field is SHOWN and DISABLED rather than
   * hidden: hiding it makes a declared capability look nonexistent, while
   * allowing it would bind a control that renders against nothing.
   */
  selectable: boolean;
}

/**
 * Mapping types faceted as a RANGE rather than a list of values.
 *
 * Dates and numbers have effectively unbounded cardinality — one bucket per distinct
 * instant — so a multiselect over them lists thousands of unusable options. This used
 * to be a hardcoded check for the physical field named `created_at`, which meant every
 * OTHER date (`updated_at`, or a schema date such as `rights.expires_at`) silently
 * became a multiselect over raw timestamps.
 */
const RANGE_MAPPING_TYPES = new Set([
  'date',
  'long',
  'integer',
  'short',
  'byte',
  'double',
  'float',
]);

export interface ProfileEditorDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /** Omit to create; pass a profile to edit it. */
  profile?: SearchProfile;
}

/** A titled group of related controls. Defined at module scope for the same
 *  remount reason as `FieldPicker` below. */
function Section({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
  return (
    <section className="space-y-3">
      <div className="border-b border-[var(--surface-border)] pb-1.5">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-text-secondary">
          {title}
        </h3>
        {hint ? <p className="mt-1 text-xs text-text-secondary">{hint}</p> : null}
      </div>
      {children}
    </section>
  );
}

/**
 * A capability-scoped field picker.
 *
 * Defined at module scope, NOT inside the dialog: a component created during
 * render is a new type on every keystroke, so React remounts it and the field
 * loses focus mid-typing.
 */
function FieldPicker({
  label,
  hint,
  items,
  selected,
  onToggle,
  testId,
  emptyLabel,
  unboundLabel,
  countLabel,
  filterLabel,
  noMatchLabel,
}: {
  label: string;
  hint: string;
  items: FieldOption[];
  selected: string[];
  onToggle: (id: string) => void;
  testId: string;
  emptyLabel: string;
  unboundLabel: string;
  countLabel: string;
  filterLabel: string;
  noMatchLabel: string;
}) {
  const [query, setQuery] = useState('');
  // Deferred so typing stays responsive on a catalog of hundreds of fields; the list
  // catches up once React is idle, which is the debounce without a timer.
  const deferredQuery = useDeferredValue(query.trim().toLocaleLowerCase());
  const visible = deferredQuery
    ? items.filter((item) =>
        [item.name, item.id, item.physicalField ?? ''].some((text) =>
          text.toLocaleLowerCase().includes(deferredQuery)
        )
      )
    : items;
  return (
    <div data-testid={testId}>
      <div className="flex items-baseline justify-between gap-2">
        <p className="text-sm font-medium text-text">{label}</p>
        {/* The count is on the header because the list is scrollable: with the
            selection scrolled out of view there was no way to tell a picker with
            three fields chosen from one with none. */}
        <Badge variant={selected.length > 0 ? 'primary' : 'default'}>{countLabel}</Badge>
      </div>
      <p className="mb-2 text-xs text-text-secondary">{hint}</p>
      {items.length === 0 ? (
        <p className="rounded-lg border border-[var(--surface-border)] px-3 py-2 text-sm text-text-secondary">
          {emptyLabel}
        </p>
      ) : (
        <div className="space-y-2">
          {/* Filters the already-loaded options only. A selected field hidden by the
              filter stays selected; the header count still includes it. */}
          <Input
            size="sm"
            aria-label={filterLabel}
            placeholder={filterLabel}
            value={query}
            onChange={setQuery}
            data-testid={`${testId}-filter`}
          />
          {visible.length === 0 ? (
            <p className="rounded-lg border border-[var(--surface-border)] px-3 py-2 text-sm text-text-secondary">
              {noMatchLabel}
            </p>
          ) : (
            <div className="flex max-h-56 flex-col gap-1 overflow-y-auto rounded-lg border border-[var(--surface-border)] p-2">
              {visible.map((item) => (
                // `w-full` because the Switch primitive's root is `inline-flex`: left to
                // itself, two fields shared a line and each name ran into the previous
                // row's physical target.
                <Switch
                  key={item.id}
                  className="w-full rounded-md px-1 py-0.5 hover:bg-[var(--surface-bg-hover)]"
                  isSelected={selected.includes(item.id)}
                  isDisabled={!item.selectable}
                  onChange={() => onToggle(item.id)}
                  data-testid={`${testId}-${item.id}`}
                >
                  {/* Friendly name first, physical target right-aligned — an operator
                  needs both to reason about why a control behaves as it does. */}
                  <span className="flex min-w-0 flex-1 items-center justify-between gap-3">
                    <span className="truncate text-text">{item.name}</span>
                    {item.selectable ? (
                      <span className="shrink-0 font-mono text-xs text-text-secondary">
                        {item.physicalField}
                      </span>
                    ) : (
                      // Names WHY it cannot be picked. Without this the row reads as an
                      // arbitrarily disabled control.
                      <span className="shrink-0 text-xs text-status-warning-text">
                        {unboundLabel}
                      </span>
                    )}
                  </span>
                </Switch>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

type ScopeValue = SearchScopeValue;

export function ProfileEditorDialog({ isOpen, onClose, profile }: ProfileEditorDialogProps) {
  const { t } = useI18n('settings');
  const isEdit = Boolean(profile);

  const create = useCreateSearchProfile();
  const update = useUpdateSearchProfile();
  // The projection's FULL activated catalog — not the edited profile's coverage
  // report, which only ever contains fields the profile already binds.
  const { data: catalog } = useBindableFields();

  const [name, setName] = useState(profile?.display.name ?? '');
  const [description, setDescription] = useState(profile?.display.description ?? '');
  const [allowUserSelection, setAllowUserSelection] = useState(
    profile?.display.allowUserSelection ?? true
  );
  const [selectionPermission, setSelectionPermission] = useState(
    profile?.availability.selectionPermission ?? ''
  );
  // The profile's vector lanes — which embedding indexes, and so which embedding spaces
  // (Marengo 3.0 on Bedrock, Marengo 3.5 on TwelveLabs, …), it retrieves from. Authored
  // beside the knowledge-base switch below: an index lane and a knowledge-base lane are
  // both semantic, can be combined, and each is queried with its own model.
  const [vectorChannels, setVectorChannels] = useState<
    NonNullable<CreateSearchProfileInput['channels']>
  >(() => (profile?.channels ?? []).filter((c) => c.kind === 'vector').map((c) => ({ ...c })));
  // The tenant's knowledge base, if it has one. A provider channel is the ONE kind of
  // semantic lane this form can author, because it needs no route, no encoder and no
  // index — only the provider's id — so the control is a switch rather than a channel
  // editor. Offered only while the provider is queryable (READY/SYNCING): a channel
  // over a provisioning provider would publish as a user-visible "results are
  // partial" degradation on every semantic search until the first sync completed.
  const { data: providersData } = useSearchProviders();
  const activeProvider = providersData?.providers.find((p) => p.queryable) ?? null;
  const [useKnowledgeBase, setUseKnowledgeBase] = useState(hasProviderChannel(profile?.channels));
  // Ranking from the provider alone. Stored on the profile rather than derived, so an
  // author who switched it on keeps it after a reload — and so turning the knowledge base
  // off and on again does not silently re-fuse the lanes they excluded.
  // Entities exist exactly when the profile has an entity channel; the
  // switch below adds or removes that channel, so it starts from whether one exists.
  const [entitiesEnabled, setEntitiesEnabled] = useState(
    Boolean(profile?.channels?.some((c) => c.projection === ENTITY_CHANNEL_PROJECTION))
  );
  // Scope policy: which kinds searches open on, and whether the reader may change it.
  const [defaultScope, setDefaultScope] = useState<ScopeValue>(
    profile?.scope?.defaultScope ?? 'all'
  );
  // How the intent router combines with this profile's channel weights.
  const [routingMode, setRoutingMode] = useState<RoutingMode>(
    profile?.fusion?.routingMode ?? 'replace'
  );
  const [scopeSelectable, setScopeSelectable] = useState(profile?.scope?.userSelectable ?? true);
  // Entity FILTERING on media: a switch for `and` | `none`, a depth pick.
  const [entityFilterNarrows, setEntityFilterNarrows] = useState(
    (profile?.entities?.assetCombination ?? 'and') === 'and'
  );
  const [entityLinkDepth, setEntityLinkDepth] = useState<'direct' | 'related'>(
    profile?.entities?.linkDepth ?? 'related'
  );
  const [providerOnly, setProviderOnly] = useState(
    profile?.retrievalPolicy?.retrievalMode === 'provider'
  );
  const knowledgeBaseAvailable = activeProvider !== null || hasProviderChannel(profile?.channels);
  // What the profile searches. Assets are not optional — a profile that targets
  // nothing answers every query with nothing — so only the segment half is a
  // choice. Initialised from the profile being EDITED, which is the whole point:
  // this used to be hardcoded to `['assets']` on create *and* update, so opening
  // the tenant's blended profile and pressing Save silently downgraded it to
  // asset-only and the moment rows vanished from the search page with no
  // indication why.
  const [searchesSegments, setSearchesSegments] = useState(
    profile?.targets?.includes('segments') ?? false
  );
  const [semanticDefaultOn, setSemanticDefaultOn] = useState(
    profile?.retrievalPolicy?.semanticDefault ?? false
  );
  const [showSemanticToggle, setShowSemanticToggle] = useState(
    profile?.retrievalPolicy.showSemanticToggle ?? false
  );
  const [implicitOperator, setImplicitOperator] = useState(
    profile?.retrievalPolicy.keyword.syntax.implicitOperator ?? 'and'
  );
  const [allowNegation, setAllowNegation] = useState(
    profile?.retrievalPolicy.keyword.syntax.allowNegation ?? false
  );
  const [maxTerms, setMaxTerms] = useState(
    String(profile?.retrievalPolicy.keyword.syntax.maxTerms ?? 20)
  );
  const [keywordFieldIds, setKeywordFieldIds] = useState<string[]>(
    keywordBindingsOf(profile).map((b) => b.fieldId)
  );
  const [facetFieldIds, setFacetFieldIds] = useState<string[]>(
    profile?.facets.map((f) => f.fieldId) ?? []
  );
  const [sortFieldIds, setSortFieldIds] = useState<string[]>(
    profile?.sorts.map((s) => s.fieldId) ?? []
  );
  const [error, setError] = useState<string | null>(null);

  /**
   * Options per picker, scoped by what each field is ELIGIBLE for.
   *
   * A field appears under "Searchable" only if the projection can serve it as a
   * keyword clause, under "Facets" only if it can aggregate, and so on — so the
   * form cannot express a profile the publish gate would reject. The physical
   * target shown is the one for THAT operation: `title` under Searchable but
   * `title.keyword` under Sort, because one logical field resolves differently
   * per operation.
   */
  const { keywordOptions, facetOptions, sortOptions } = useMemo(() => {
    const keyword: FieldOption[] = [];
    const facet: FieldOption[] = [];
    const sort: FieldOption[] = [];
    for (const field of catalog?.fields ?? []) {
      const name = field.displayName || field.fieldId;
      // Visibility follows Schema's DECLARED ceiling; selectability follows
      // whether the projection actually bound it for that operation.
      if (field.declaredCeiling.keyword) {
        keyword.push({
          id: field.fieldId,
          name,
          physicalField: field.physicalFields.keyword ?? null,
          mappingType: field.mappingType,
          selectable: field.keywordEligible,
        });
      }
      if (field.declaredCeiling.facet) {
        facet.push({
          id: field.fieldId,
          name,
          physicalField: field.physicalFields.facet ?? null,
          mappingType: field.mappingType,
          selectable: field.facetEligible,
        });
      }
      if (field.declaredCeiling.sort) {
        sort.push({
          id: field.fieldId,
          name,
          physicalField: field.physicalFields.sort ?? null,
          // The SORT target can be mapped differently from the facet target
          // (`title` vs `title.keyword`), so the sort picker reports its own type.
          mappingType: field.sortMappingType ?? field.mappingType,
          selectable: field.sortable,
        });
      }
    }
    return { keywordOptions: keyword, facetOptions: facet, sortOptions: sort };
  }, [catalog]);

  /**
   * field id -> owning projection, from the catalog.
   *
   * A keyword binding has to be written to the channel reading the projection that holds
   * the field; the catalog is the only thing that knows which. Inferring it from the field
   * id's prefix would reintroduce exactly the physical-name coupling the catalog exists to
   * remove.
   */
  const projectionByFieldId = useMemo(
    () =>
      new Map(
        (catalog?.fields ?? [])
          .filter((field) => field.projection)
          .map((field) => [field.fieldId, field.projection as string])
      ),
    [catalog]
  );

  /**
   * Every lane the save will send, in one place so the payload and the mode shown above
   * it can never disagree. The endpoint REPLACES the profile, so this is the whole set:
   *   * the lexical lanes, rewritten from the author's keyword selection;
   *   * the vector lanes, replaced by the indexes picked under "Embedding indexes";
   *   * the knowledge-base lane, on or off from its switch;
   *   * the entity rail, travelling with the entity lens switch.
   */
  const outgoingChannels = withEntityChannel(
    withProviderChannel(
      withVectorChannels(
        channelsWithKeywordSelection({
          profile,
          selection: keywordFieldIds,
          projectionOf: (fieldId) => projectionByFieldId.get(fieldId) ?? null,
          fallbackProjection:
            profile?.channels?.find((c) => c.kind === 'lexical')?.projection ?? null,
        }),
        vectorChannels
      ),
      {
        enabled: useKnowledgeBase,
        // Re-pointed at the tenant's CURRENT provider on every save, so a profile
        // authored against a provider that was since deleted and re-created follows
        // the replacement instead of naming a knowledge base that no longer exists.
        providerId:
          activeProvider?.providerId ??
          profile?.channels?.find((c) => c.kind === 'provider')?.providerId ??
          null,
      }
    ),
    entitiesEnabled
  );
  // DERIVED, not chosen: the server refuses `searchMode` and derives it from the channels,
  // so the form shows what the channels it is about to send derive to. Adding an
  // embedding index or switching the knowledge base on shows `hybrid` (or `embedding`)
  // before the author saves; removing the last semantic lane drops back to `keyword`.
  const searchMode: SearchMode = deriveSearchMode(outgoingChannels);
  // Whether the semantic half will run at publish — every index lane names its route and
  // query model, and the knowledge-base lane its provider. The mode warnings key off this
  // rather than off the knowledge-base switch alone, now that an index lane runs too.
  const semanticRunnable = semanticLanesExecutable(outgoingChannels);

  // Only a mode with a semantic half may offer the toggle. In `keyword` the control
  // is not rendered at all rather than rendered-and-disabled: the profile has nothing
  // to expose there, and a greyed switch invites the author to look for the way to
  // enable it.
  const offersSemanticToggle = SEMANTIC_MODES.includes(searchMode);

  const toggle = (list: string[], id: string, set: (next: string[]) => void) => {
    set(list.includes(id) ? list.filter((x) => x !== id) : [...list, id]);
  };

  /**
   * The request body for create and update.
   *
   * `PUT` REPLACES the stored record: the backend rebuilds the profile from this body
   * alone, so anything omitted reverts to a dataclass default. The form owns roughly a
   * third of a profile's fields, which means every OTHER field has to be carried
   * through explicitly from `profile`.
   *
   * That is the same defect class as the `targets: ['assets']` hardcoding this dialog
   * already fixed, and it fails the same way: opening a tuned profile and pressing Save
   * degraded it — boosts flattened, a stored `asc` sort flipped to `desc`, highlight
   * dropped, slash-menu commands and ranking rules erased, the moment-merge span reset
   * — with nothing on screen indicating any of it.
   *
   * Two rules, applied consistently below:
   *   * a field the form OWNS takes the form's value;
   *   * a field it does not own takes the stored value, and only a field the author has
   *     just ADDED falls back to a default.
   */
  const buildPayload = (): CreateSearchProfileInput => ({
    display: {
      name: name.trim(),
      description: description.trim(),
      allowUserSelection,
      // No icon control in this form.
      icon: profile?.display.icon ?? null,
    },
    availability: {
      // An empty string means "no permission required" — send null so the backend
      // stores an absent gate rather than a permission literally named "".
      selectionPermission: selectionPermission.trim() || null,
      allowUserDefault: profile?.availability.allowUserDefault ?? true,
    },
    targets: [
      'assets',
      ...(searchesSegments ? ['segments'] : []),
      ...(entitiesEnabled ? ['entities'] : []),
    ],
    momentMerge: profile?.momentMerge ?? undefined,
    retrievalPolicy: {
      // `searchMode` is NOT sent: it is derived from the channels and the server refuses
      // it. Sending it was a hard 400 on every create and update from this dialog.
      // Never sent on in a mode that has no semantic half — the publish gate would
      // name the mismatch, and the query path would force it off anyway.
      showSemanticToggle: offersSemanticToggle && showSemanticToggle,
      // Provider-backed retrieval is semantic on every search, so the stored default is
      // forced true rather than left to say something the query path will not honour.
      semanticDefault: useKnowledgeBase && providerOnly ? true : semanticDefaultOn,
      // Forced back to fusing every channel when the knowledge base is switched off: a
      // profile with no provider channel that still claimed `provider` retrieval would
      // rank from nothing at all, which reads as "search is broken" rather than as a
      // configuration the author chose.
      retrievalMode: useKnowledgeBase && providerOnly ? 'provider' : 'channels',
      keyword: {
        syntax: {
          // The stored policy first, so the seven syntax knobs with no control
          // (allowQuotedPhrases, allowExplicitOperators, allowedExplicitOperators,
          // allowParentheses, minimumShouldMatch, maxOrGroups, commaOperator) survive
          // the replace instead of snapping back to the backend defaults.
          ...profile?.retrievalPolicy.keyword.syntax,
          implicitOperator,
          allowNegation,
          maxTerms: Number(maxTerms) || 20,
        },
        // `fieldBindings` is NOT sent either. It is the derived read view; the bindings
        // go on the channel that holds each field, below.
      },
    },
    // The author's keyword selection, written back to the lexical channel that owns each
    // field's projection — and carrying every vector channel through untouched, because
    // this endpoint REPLACES the profile and an omitted lane is a deleted lane.
    // Entity FILTER behaviour; whether entities exist is the channel the switch adds.
    entities: {
      scopeTypes: profile?.entities?.scopeTypes ?? [],
      assetCombination: entityFilterNarrows ? 'and' : 'none',
      linkDepth: entityLinkDepth,
    },
    // A scope that needs the entity rail is only offered while it exists, so this is always
    // servable; the server's `defaultScopeUnavailable` gate is the backstop.
    scope: {
      // `all` means every side the profile has, so it is always servable; an entity-only
      // choice without the entity rail falls back to it.
      defaultScope: !entitiesEnabled && defaultScope === 'entities' ? 'all' : defaultScope,
      userSelectable: scopeSelectable,
    },
    // The WHOLE stored fusion block with the routing mode changed: the server replaces the
    // block, and a partial one would reset the channel weights and rrfK. Omitted on create
    // unless the author picked a non-default mode, so the server's defaults apply.
    ...(profile?.fusion || routingMode !== 'replace'
      ? { fusion: { ...(profile?.fusion ?? {}), routingMode } }
      : {}),
    channels: outgoingChannels,
    facets: facetFieldIds.map((fieldId) => {
      const stored = profile?.facets.find((f) => f.fieldId === fieldId);
      const option = facetOptions.find((o) => o.id === fieldId);
      return {
        fieldId,
        // A stored control is the author's choice and is kept. Only a NEWLY added
        // field derives its control, and it derives it from the field's TYPE rather
        // than from a hardcoded physical name.
        control:
          stored?.control ??
          ((RANGE_MAPPING_TYPES.has(option?.mappingType ?? '')
            ? 'range'
            : 'multiselect') as FacetControl),
        required: stored?.required ?? false,
        // The editor does not author labels yet; a save must not erase the ones set
        // through the API, because the server replaces the facet list from the body.
        ...(stored?.label ? { label: stored.label } : {}),
      };
    }),
    sorts: sortFieldIds.map((fieldId) => {
      const stored = profile?.sorts.find((s) => s.fieldId === fieldId);
      return {
        fieldId,
        // Forcing `desc` silently flipped a stored ascending sort.
        defaultOrder: stored?.defaultOrder ?? 'desc',
        required: stored?.required ?? false,
      };
    }),
    // No editor for either; both are erased by the replace if not echoed.
    inlineCommands: profile?.inlineCommands ?? [],
    rankingRules: profile?.rankingRules ?? [],
    suggestFieldIds: profile?.suggestFieldIds ?? [],
  });

  const submit = async () => {
    setError(null);
    if (!name.trim()) {
      setError(t('SEARCH_PROFILES.EDITOR.NAME_REQUIRED'));
      return;
    }
    if (keywordFieldIds.length === 0) {
      // A profile with no keyword field answers every text query with nothing,
      // which reads as an empty index rather than a misconfiguration.
      setError(t('SEARCH_PROFILES.EDITOR.KEYWORD_REQUIRED'));
      return;
    }
    try {
      if (isEdit && profile) {
        await update.mutateAsync({ id: profile.profileId, data: buildPayload() });
      } else {
        await create.mutateAsync(buildPayload());
      }
      onClose();
    } catch (err) {
      logger.error('Saving the search profile failed', { error: err });
      setError(t('SEARCH_PROFILES.EDITOR.SAVE_FAILED'));
    }
  };

  const isSaving = create.isPending || update.isPending;

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={
        isEdit ? t('SEARCH_PROFILES.EDITOR.EDIT_TITLE') : t('SEARCH_PROFILES.EDITOR.CREATE_TITLE')
      }
      // The dialog box is the scroll container and carries `p-6`; `sticky bottom-0` on a
      // footer INSIDE it sticks to the content box, 24px above the true bottom, and drifts
      // as the body scrolls — the "bottom bar moves" defect. So the box gets no padding
      // and no scrolling of its own; this column owns both. Header and footer are fixed
      // siblings, only the body scrolls, and the footer is at the bottom because it IS
      // the bottom.
      //
      // `overflow-clip`, NOT `overflow-hidden`. Both clip identically, but `hidden` still
      // creates a SCROLL CONTAINER — it only suppresses the scrollbar, and the box stays
      // programmatically scrollable. Selecting a sort option or switching the entity lens
      // moves focus, React Aria scrolls the focused element into view, and the browser
      // chose this box: `scrollTop` jumped to 1140 px, carrying the header, body and footer
      // out of the visible area with no scrollbar to bring them back. The dialog looked
      // blank and nothing could be reached. `clip` creates no scroll container, so there is
      // nothing for a focus scroll to move (measured: scrollTop stays 0, footer stays put).
      className="flex max-h-full flex-col p-0 overflow-clip"
    >
      <div className="flex min-h-0 flex-1 flex-col" data-testid="profile-editor">
        <header className="shrink-0 border-b border-[var(--surface-border)] px-6 pt-6 pb-4">
          <h2 className="text-lg font-semibold text-text">
            {isEdit
              ? t('SEARCH_PROFILES.EDITOR.EDIT_TITLE')
              : t('SEARCH_PROFILES.EDITOR.CREATE_TITLE')}
          </h2>
          <p className="mt-1 text-sm text-text-secondary">{t('SEARCH_PROFILES.EDITOR.SUBTITLE')}</p>
        </header>

        <div
          className="min-h-0 flex-1 space-y-6 overflow-y-auto px-6 py-6"
          data-testid="profile-editor-body"
        >
          <Section title={t('SEARCH_PROFILES.EDITOR.SECTION_IDENTITY')}>
            <div className="space-y-3">
              <Input
                label={t('SEARCH_PROFILES.EDITOR.NAME')}
                value={name}
                onChange={setName}
                data-testid="profile-editor-name"
              />
              <Input
                label={t('SEARCH_PROFILES.EDITOR.DESCRIPTION')}
                value={description}
                onChange={setDescription}
                data-testid="profile-editor-description"
              />
            </div>
          </Section>

          <Section
            title={t('SEARCH_PROFILES.EDITOR.SECTION_MODE')}
            hint={t('SEARCH_PROFILES.EDITOR.SEARCH_MODE_HINT')}
          >
            <div className="space-y-3">
              {/* Read-only, because the mode is DERIVED from the declared channels and the
                server refuses it as an input. This was a Select, which is why every Save
                from this dialog failed: the value it sent could not be accepted. Shown
                rather than hidden — the mode governs whether the Semantic toggle below is
                offered at all, so an author needs to see it to understand the form. */}
              <div>
                <p className="text-xs font-medium text-text-secondary">
                  {t('SEARCH_PROFILES.EDITOR.SEARCH_MODE')}
                </p>
                <p className="mt-1 text-sm text-text" data-testid="profile-editor-search-mode">
                  {t(
                    searchMode === 'hybrid'
                      ? 'SEARCH_PROFILES.EDITOR.MODE_HYBRID'
                      : searchMode === 'embedding'
                        ? 'SEARCH_PROFILES.EDITOR.MODE_EMBEDDING'
                        : 'SEARCH_PROFILES.EDITOR.MODE_KEYWORD'
                  )}
                </p>
                <p className="mt-1 text-xs text-text-secondary">
                  {t('SEARCH_PROFILES.EDITOR.SEARCH_MODE_DERIVED')}
                </p>
              </div>

              {/* What the chosen mode will DO at publish, said before saving rather than
                discovered afterwards as a status badge. No vector read path is active,
                so `hybrid` runs its keyword half only and `embedding` cannot run at all.
                A callout rather than one line of coloured text: this changes whether the
                profile can serve queries at all. */}
              {searchMode === 'hybrid' && !semanticRunnable ? (
                <p
                  className="flex items-start gap-2 rounded-lg border border-status-warning-text/25 bg-status-warning-bg/50 px-3 py-2 text-xs text-status-warning-text"
                  data-testid="profile-editor-mode-warning"
                >
                  <AlertTriangle aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  {t('SEARCH_PROFILES.EDITOR.MODE_HYBRID_WARNING')}
                </p>
              ) : null}
              {searchMode === 'embedding' && !semanticRunnable ? (
                <p
                  className="flex items-start gap-2 rounded-lg border border-status-error-text/25 bg-status-error-bg/50 px-3 py-2 text-xs text-status-error-text"
                  data-testid="profile-editor-mode-warning"
                >
                  <Ban aria-hidden="true" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                  {t('SEARCH_PROFILES.EDITOR.MODE_EMBEDDING_WARNING')}
                </p>
              ) : null}

              {/* Embedding indexes: the vector lanes. Beside the knowledge base, not instead
                of it — Marengo 3.0 (Bedrock) and Marengo 3.5 (TwelveLabs) indexes and the
                tenant's knowledge base are all semantic lanes and fuse in one profile. */}
              <div className="space-y-2">
                <p className="text-sm font-medium text-text">
                  {t('SEARCH_PROFILES.EDITOR.SECTION_SEMANTIC')}
                </p>
                <p className="text-xs text-text-secondary">
                  {t('SEARCH_PROFILES.EDITOR.SECTION_SEMANTIC_HINT')}
                </p>
                <SemanticChannelsSection channels={vectorChannels} onChange={setVectorChannels} />
              </div>

              {knowledgeBaseAvailable ? (
                <>
                  <Switch
                    isSelected={useKnowledgeBase}
                    onChange={setUseKnowledgeBase}
                    data-testid="profile-editor-use-knowledge-base"
                  >
                    {t('SEARCH_PROFILES.EDITOR.USE_KNOWLEDGE_BASE')}
                  </Switch>
                  <p className="text-xs text-text-secondary">
                    {activeProvider
                      ? t('SEARCH_PROFILES.EDITOR.USE_KNOWLEDGE_BASE_HINT', {
                          name: activeProvider.name,
                        })
                      : t('SEARCH_PROFILES.EDITOR.USE_KNOWLEDGE_BASE_UNAVAILABLE')}
                  </p>
                  {/* Offered only once the knowledge base is actually switched on: ranking
                    from a provider alone is meaningless without one, and a control that
                    silently does nothing is worse than an absent one. */}
                  {useKnowledgeBase ? (
                    <>
                      <Switch
                        isSelected={providerOnly}
                        onChange={setProviderOnly}
                        data-testid="profile-editor-provider-only"
                      >
                        {t('SEARCH_PROFILES.EDITOR.PROVIDER_ONLY')}
                      </Switch>
                      <p className="text-xs text-text-secondary">
                        {t('SEARCH_PROFILES.EDITOR.PROVIDER_ONLY_HINT')}
                      </p>
                      {providerOnly ? (
                        <p
                          className="flex items-start gap-2 rounded-lg border border-status-warning-text/25 bg-status-warning-bg/50 px-3 py-2 text-xs text-status-warning-text"
                          data-testid="profile-editor-provider-only-warning"
                        >
                          <AlertTriangle
                            aria-hidden="true"
                            className="mt-0.5 h-3.5 w-3.5 shrink-0"
                          />
                          {t('SEARCH_PROFILES.EDITOR.PROVIDER_ONLY_WARNING')}
                        </p>
                      ) : null}
                    </>
                  ) : null}
                </>
              ) : null}

              {offersSemanticToggle ? (
                <>
                  <Switch
                    isSelected={showSemanticToggle}
                    onChange={setShowSemanticToggle}
                    data-testid="profile-editor-show-semantic-toggle"
                  >
                    {t('SEARCH_PROFILES.EDITOR.SHOW_SEMANTIC_TOGGLE')}
                  </Switch>
                  {/* Independent of whether the switch is SHOWN. Hiding the control does not
                    decide what it was hiding: hidden-and-always-on is how a profile that
                    should always search semantically is expressed, and reading the two
                    settings as one is what made a hidden toggle mean "off". */}
                  {providerOnly ? null : (
                    <>
                      <Switch
                        isSelected={semanticDefaultOn}
                        onChange={setSemanticDefaultOn}
                        data-testid="profile-editor-semantic-default"
                      >
                        {t('SEARCH_PROFILES.EDITOR.SEMANTIC_DEFAULT')}
                      </Switch>
                      <p className="text-xs text-text-secondary">
                        {t(
                          showSemanticToggle
                            ? 'SEARCH_PROFILES.EDITOR.SEMANTIC_DEFAULT_HINT_SHOWN'
                            : 'SEARCH_PROFILES.EDITOR.SEMANTIC_DEFAULT_HINT_HIDDEN'
                        )}
                      </p>
                    </>
                  )}
                  {providerOnly ? (
                    <p
                      className="text-xs text-text-secondary"
                      data-testid="profile-editor-semantic-forced"
                    >
                      {t('SEARCH_PROFILES.EDITOR.SEMANTIC_ALWAYS_ON_PROVIDER')}
                    </p>
                  ) : null}
                </>
              ) : null}

              {/* How the intent router combines with this profile's channel weights. Only
                meaningful where two or more lanes fuse; the router is never consulted
                otherwise, whatever this says. */}
              {providerOnly ? null : (
                <div>
                  <span className="text-sm text-text">
                    {t('SEARCH_PROFILES.EDITOR.ROUTING_MODE')}
                  </span>
                  <p className="mb-2 text-xs text-text-secondary">
                    {t('SEARCH_PROFILES.EDITOR.ROUTING_MODE_HINT')}
                  </p>
                  <SegmentedGroup
                    aria-label={t('SEARCH_PROFILES.EDITOR.ROUTING_MODE')}
                    value={routingMode}
                    onChange={(v) => setRoutingMode(v as RoutingMode)}
                    data-testid="profile-editor-routing-mode"
                  >
                    <Segment value="replace">{t('SEARCH_PROFILES.EDITOR.ROUTING_REPLACE')}</Segment>
                    <Segment value="multiply">
                      {t('SEARCH_PROFILES.EDITOR.ROUTING_MULTIPLY')}
                    </Segment>
                    <Segment value="off">{t('SEARCH_PROFILES.EDITOR.ROUTING_OFF')}</Segment>
                  </SegmentedGroup>
                </div>
              )}

              {/* What the profile searches. Assets are implicit and not offered as a
                choice: a profile targeting neither kind answers every query with
                nothing. Turning segments on makes the search page render the blended
                list — asset rows and timed moment rows in one ranking — because the
                page reads this from the profile's capabilities, not from whatever the
                first page of results happened to contain. */}
              <Switch
                isSelected={searchesSegments}
                onChange={setSearchesSegments}
                data-testid="profile-editor-searches-segments"
              >
                {t('SEARCH_PROFILES.EDITOR.SEARCH_SEGMENTS')}
              </Switch>
              <p className="text-xs text-text-secondary">
                {t('SEARCH_PROFILES.EDITOR.SEARCH_SEGMENTS_HINT')}
              </p>
            </div>
          </Section>

          <Section title={t('SEARCH_PROFILES.EDITOR.SECTION_FIELDS')}>
            <div className="space-y-4">
              <FieldPicker
                testId="profile-editor-keyword"
                label={t('SEARCH_PROFILES.EDITOR.KEYWORD_FIELDS')}
                hint={t('SEARCH_PROFILES.EDITOR.KEYWORD_HINT')}
                items={keywordOptions}
                selected={keywordFieldIds}
                onToggle={(id) => toggle(keywordFieldIds, id, setKeywordFieldIds)}
                emptyLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_BOUND')}
                unboundLabel={t('SEARCH_PROFILES.EDITOR.NOT_BOUND')}
                filterLabel={t('SEARCH_PROFILES.EDITOR.FILTER_FIELDS')}
                noMatchLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_MATCH')}
                countLabel={t('SEARCH_PROFILES.EDITOR.SELECTED_COUNT', {
                  n: keywordFieldIds.length,
                })}
              />
              <FieldPicker
                testId="profile-editor-facets"
                label={t('SEARCH_PROFILES.EDITOR.FACET_FIELDS')}
                hint={t('SEARCH_PROFILES.EDITOR.FACET_HINT')}
                items={facetOptions}
                selected={facetFieldIds}
                onToggle={(id) => toggle(facetFieldIds, id, setFacetFieldIds)}
                emptyLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_BOUND')}
                unboundLabel={t('SEARCH_PROFILES.EDITOR.NOT_BOUND')}
                filterLabel={t('SEARCH_PROFILES.EDITOR.FILTER_FIELDS')}
                noMatchLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_MATCH')}
                countLabel={t('SEARCH_PROFILES.EDITOR.SELECTED_COUNT', {
                  n: facetFieldIds.length,
                })}
              />
              <FieldPicker
                testId="profile-editor-sorts"
                label={t('SEARCH_PROFILES.EDITOR.SORT_FIELDS')}
                hint={t('SEARCH_PROFILES.EDITOR.SORT_HINT')}
                items={sortOptions}
                selected={sortFieldIds}
                onToggle={(id) => toggle(sortFieldIds, id, setSortFieldIds)}
                emptyLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_BOUND')}
                unboundLabel={t('SEARCH_PROFILES.EDITOR.NOT_BOUND')}
                filterLabel={t('SEARCH_PROFILES.EDITOR.FILTER_FIELDS')}
                noMatchLabel={t('SEARCH_PROFILES.EDITOR.NO_FIELDS_MATCH')}
                countLabel={t('SEARCH_PROFILES.EDITOR.SELECTED_COUNT', {
                  n: sortFieldIds.length,
                })}
              />
            </div>
          </Section>

          {/* Entity lens (plan E.2). Offered whenever the tenant has entity types — the
            channel that serves it is added with the switch, so this section cannot claim
            a rail the profile lacks. */}
          <Section
            title={t('SEARCH_PROFILES.EDITOR.SECTION_ENTITIES')}
            hint={t('SEARCH_PROFILES.EDITOR.SECTION_ENTITIES_HINT')}
          >
            <div className="space-y-3">
              <Switch
                isSelected={entitiesEnabled}
                onChange={setEntitiesEnabled}
                data-testid="profile-editor-entities-enabled"
              >
                {t('SEARCH_PROFILES.EDITOR.ENTITIES_ENABLED')}
              </Switch>
              {entitiesEnabled ? (
                <>
                  <p className="text-xs text-text-secondary">
                    {t('SEARCH_PROFILES.EDITOR.ENTITIES_ENABLED_HINT')}
                  </p>
                  <div>
                    <span className="text-sm text-text">
                      {t('SEARCH_PROFILES.EDITOR.DEFAULT_SCOPE')}
                    </span>
                    <p className="mb-2 text-xs text-text-secondary">
                      {t('SEARCH_PROFILES.EDITOR.DEFAULT_SCOPE_HINT')}
                    </p>
                    <SegmentedGroup
                      aria-label={t('SEARCH_PROFILES.EDITOR.DEFAULT_SCOPE')}
                      value={defaultScope}
                      onChange={(v) => setDefaultScope(v as ScopeValue)}
                      data-testid="profile-editor-default-scope"
                    >
                      <Segment value="assets">{t('SEARCH_PROFILES.EDITOR.SCOPE_ASSETS')}</Segment>
                      <Segment value="entities">
                        {t('SEARCH_PROFILES.EDITOR.SCOPE_ENTITIES')}
                      </Segment>
                      <Segment value="all">{t('SEARCH_PROFILES.EDITOR.SCOPE_ALL')}</Segment>
                    </SegmentedGroup>
                  </div>
                  <Switch
                    isSelected={scopeSelectable}
                    onChange={setScopeSelectable}
                    data-testid="profile-editor-scope-selectable"
                  >
                    {t('SEARCH_PROFILES.EDITOR.SCOPE_SELECTABLE')}
                  </Switch>
                  <Switch
                    isSelected={entityFilterNarrows}
                    onChange={setEntityFilterNarrows}
                    data-testid="profile-editor-entity-filter-assets"
                  >
                    {t('SEARCH_PROFILES.EDITOR.ENTITY_FILTER_ASSETS')}
                  </Switch>
                  <p className="text-xs text-text-secondary">
                    {t('SEARCH_PROFILES.EDITOR.ENTITY_FILTER_ASSETS_HINT')}
                  </p>
                  {entityFilterNarrows ? (
                    <div>
                      <span className="text-sm text-text">
                        {t('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH')}
                      </span>
                      <p className="mb-2 text-xs text-text-secondary">
                        {t('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH_HINT')}
                      </p>
                      <SegmentedGroup
                        aria-label={t('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH')}
                        value={entityLinkDepth}
                        onChange={(v) => setEntityLinkDepth(v as 'direct' | 'related')}
                        data-testid="profile-editor-entity-link-depth"
                      >
                        <Segment value="related">
                          {t('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH_RELATED')}
                        </Segment>
                        <Segment value="direct">
                          {t('SEARCH_PROFILES.EDITOR.ENTITY_LINK_DEPTH_DIRECT')}
                        </Segment>
                      </SegmentedGroup>
                    </div>
                  ) : null}
                </>
              ) : null}
            </div>
          </Section>

          <Section title={t('SEARCH_PROFILES.EDITOR.SECTION_SYNTAX')}>
            <div className="space-y-3">
              <div className="grid gap-3 sm:grid-cols-2">
                <Select
                  label={t('SEARCH_PROFILES.EDITOR.IMPLICIT_OPERATOR')}
                  items={[
                    { id: 'and', name: t('SEARCH_PROFILES.EDITOR.OPERATOR_AND') },
                    { id: 'or', name: t('SEARCH_PROFILES.EDITOR.OPERATOR_OR') },
                  ]}
                  selectedKey={implicitOperator}
                  onSelectionChange={(key) => setImplicitOperator(String(key))}
                  data-testid="profile-editor-implicit-operator"
                >
                  {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
                </Select>
                <Input
                  label={t('SEARCH_PROFILES.EDITOR.MAX_TERMS')}
                  type="number"
                  value={maxTerms}
                  onChange={setMaxTerms}
                  data-testid="profile-editor-max-terms"
                />
              </div>
              <Switch
                isSelected={allowNegation}
                onChange={setAllowNegation}
                data-testid="profile-editor-allow-negation"
              >
                {t('SEARCH_PROFILES.EDITOR.ALLOW_NEGATION')}
              </Switch>
            </div>
          </Section>

          <Section title={t('SEARCH_PROFILES.EDITOR.SECTION_AVAILABILITY')}>
            <div className="space-y-3">
              <Switch
                isSelected={allowUserSelection}
                onChange={setAllowUserSelection}
                data-testid="profile-editor-allow-selection"
              >
                {t('SEARCH_PROFILES.EDITOR.ALLOW_USER_SELECTION')}
              </Switch>
              <Input
                label={t('SEARCH_PROFILES.EDITOR.SELECTION_PERMISSION')}
                value={selectionPermission}
                onChange={setSelectionPermission}
                placeholder={t('SEARCH_PROFILES.EDITOR.SELECTION_PERMISSION_HINT')}
                data-testid="profile-editor-selection-permission"
              />
            </div>
          </Section>
        </div>

        {/* A fixed sibling of the scrolling body, not a sticky element inside it — see the
            note on the dialog's className. Opaque for the same reason as before: rows must
            never stay legible through the buttons. */}
        <footer className="shrink-0 space-y-3 border-t border-[var(--surface-border)] bg-[var(--color-background)] bg-gradient-to-b from-[var(--surface-raised-bg)] to-[var(--surface-raised-bg)] px-6 py-4">
          {error ? (
            <p className="text-sm text-status-error-text" data-testid="profile-editor-error">
              {error}
            </p>
          ) : null}
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onPress={onClose} data-testid="profile-editor-cancel">
              {t('SEARCH_PROFILES.EDITOR.CANCEL')}
            </Button>
            <Button
              variant="primary"
              isDisabled={isSaving}
              onPress={submit}
              data-testid="profile-editor-save"
            >
              {t('SEARCH_PROFILES.EDITOR.SAVE')}
            </Button>
          </div>
        </footer>
      </div>
    </Dialog>
  );
}
