/**
 * The inspector: the pane where a selection gets configured.
 *
 * ## Two tabs, and the split is by QUESTION, not by convenience
 *
 * The design asks for Settings|Style. Settings answers "what does this section show and
 * where" — label, visibility, placement, bindings, the relationship profile, editing,
 * actions. Style answers "how does it look", which in this contract means design-system
 * presets and nothing else, because `style` is a closed object precisely so no raw value
 * can be smuggled through it.
 *
 * The tabs exist only at SECTION scope. A group has a label and a delete; the header and
 * the view have their own single forms. Tabs over one panel would be chrome pretending to
 * be navigation.
 *
 * ## The catalogues are read here, and EVERY one of them is gated
 *
 * A binding picker is only honest if it offers what the type actually has, so this pane
 * reads the capabilities document (field names + declared types), the relationship-type
 * catalogue, the entity-type catalogue (for the Presentation Block behind the provenance
 * tags) and the entity-scoped namespace list.
 *
 * None of them are warm. The canvas renders the registry components with
 * `entityId: ''`, which is exactly how it reads NOTHING — so an ungated hook here is a new
 * request on page open, not a cache hit. All four are therefore `enabled` on the selection
 * that needs them: capabilities and namespaces on a section that binds, the relationship
 * catalogue on a profile/direction section or the view scope, the entity-type catalogue on
 * the header (the only reader of the Presentation Block). Opening the editor still issues
 * the one pinned page-open read.
 *
 * ## Findings surface HERE as well as on the canvas
 *
 * The design requires a finding to anchor to both the offending canvas section and the
 * inspector field. The canvas half is a chip on the section; this half lists the findings
 * for the current selection with the control path the server named, so an author reads the
 * same fact in both places rather than hunting.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import {
  Button,
  Input,
  Select,
  SelectItem,
  Switch,
  Tab,
  TabList,
  TabPanel,
  Tabs,
  TextArea,
} from '@/shared/components/ui/primitives';
import type {
  ViewArrangement,
  ViewDefinitionBody,
  ViewMapSize,
  ViewSectionDefinition,
} from '@/features/entities/view-renderer';
import {
  columnCount,
  effectiveSpan,
  effectiveZone,
  groupOf,
  isRailPlacement,
  resolveSectionFlags,
  zonesOf,
  type ViewColumns,
  type ViewSpan,
  type ViewZone,
} from '@/features/entities/view-renderer';
import { useEffectiveCapabilities } from '@/shared/api/capabilities';
import { useEntityTypes, useRelationshipTypes } from '@/features/entities/api';
import type { Selection } from '../store';
import type { WizardGenerationProvenance } from '../api/wizard';
import {
  findingsForHeader,
  findingsForSection,
  inspectorPathForFinding,
  type AnchoredFinding,
  type FindingsReport,
} from '../model/findings';
import {
  groupsOf,
  isVisible,
  laneColumnsOf,
  sectionById,
  sectionsOf,
  type ActionSlotPlacement,
  type ViewAspect,
  type SectionEmptyFlag,
  type ViewMediaSize,
} from '../model/composition';
import { componentLabelKey } from '../model/labelKeys';
import {
  DIRECTION_COMPONENTS,
  EDITABLE_COMPONENTS,
  HIDE_EMPTY_FIELDS_COMPONENTS,
  HIDE_WHEN_EMPTY_COMPONENTS,
  NAMESPACE_COMPONENTS,
  hasBindings,
  readsHelpText,
  readsLinking,
  readsRelationshipProfile,
} from '../model/componentCapabilities';
import { useEntityNamespaces } from '../api/catalogs';
import { ActionsGroup } from './inspector/ActionsGroup';
import { ColumnsPicker } from './inspector/ColumnsPicker';
import { BindingsGroup } from './inspector/BindingsGroup';
import { Group, Hint, SelectField } from './inspector/InspectorControls';
import { HeaderSettings } from './inspector/HeaderSettings';
import { RelationshipProfileGroup } from './inspector/RelationshipProfileGroup';
import { StyleGroup } from './inspector/StyleGroup';
import { ViewSettings } from './inspector/ViewSettings';
import { GenerationProvenancePanel } from './GenerationProvenancePanel';

export interface InspectorPaneProps {
  body: ViewDefinitionBody;
  entityTypeId: string;
  selection: Selection;
  findings: FindingsReport;
  /**
   * The AI run's own account, when this draft came from one.
   *
   * Rendered under the VIEW selection, which is the document-level scope: the provenance is about
   * the whole page, not about whichever section happens to be selected. Absent for every other
   * provenance, and {@link GenerationProvenancePanel} returns null rather than an empty card —
   * an empty provenance panel beside a wizard draft would imply a generation with nothing to
   * report.
   */
  generation?: WizardGenerationProvenance | null;
  onSetLabel: (sectionId: string, label: string) => void;
  onToggleVisible: (sectionId: string) => void;
  onSetRail: (sectionId: string, rail: boolean) => void;
  /** `null` clears the group; in a grouped view the model coerces it to the first band. */
  onSetGroup: (sectionId: string, groupId: string | null) => void;
  onSetZone: (sectionId: string, zone: ViewZone) => void;
  onSetSpan: (sectionId: string, span: ViewSpan) => void;
  /** Set a group's column preset (the group inspector). */
  onSetGroupColumns: (groupId: string, columns: ViewColumns) => void;
  /** Set the page-level grid's column preset (the view settings, for a groupless view). */
  onSetPageColumns: (columns: ViewColumns) => void;
  onCreateGroup: () => void;
  onDeleteGroup: (groupId: string) => void;
  onRenameGroup: (groupId: string, label: string) => void;
  onSetBinding: (sectionId: string, key: string, value: string | string[] | null) => void;
  onSetProfile: (sectionId: string, patch: Record<string, unknown>) => void;
  onSetStyle: (
    sectionId: string,
    patch: {
      density?: 'compact' | 'comfortable' | null;
      aspect?: ViewAspect | null;
      size?: ViewMapSize | null;
    }
  ) => void;
  onSetInlineEditing: (sectionId: string, enabled: boolean) => void;
  /** Set a section's own empty-handling flag; `null` goes back to the page default. */
  onSetEmptyFlag: (sectionId: string, flag: SectionEmptyFlag, value: boolean | null) => void;
  /** Set a page-wide empty-handling default; `null` clears it (the built-in applies). */
  onSetSectionDefault: (flag: SectionEmptyFlag, value: boolean | null) => void;
  /** Put a section on the page's link bus, or take it off (`linking`). */
  onSetLinking: (sectionId: string, enabled: boolean) => void;
  onSetHelpText: (
    sectionId: string,
    patch: { title?: string | null; body?: string | null }
  ) => void;
  onSetHeaderBinding: (key: 'titleBinding' | 'thumbnailBinding', field: string | null) => void;
  onSetHeaderList: (key: 'subtitleBindings' | 'badgeBindings', fields: string[]) => void;
  onSetHeaderAspect: (aspect: ViewAspect | null) => void;
  onSetHeaderMediaSize: (mediaSize: ViewMediaSize | null) => void;
  onSetHeaderFlag: (key: 'keyArt' | 'breadcrumb', enabled: boolean) => void;
  onSetArrangement: (arrangement: ViewArrangement) => void;
  onSetGraph: (patch: {
    enabled?: boolean;
    defaultDepth?: number | null;
    allowedDepths?: readonly number[] | null;
    relationshipTypeAllowList?: readonly string[] | null;
    launchPoints?: { headerAction?: boolean; launcherSection?: boolean };
  }) => void;
  onAddAction: (placement: ActionSlotPlacement, sectionId?: string) => void;
  onSetAction: (index: number, patch: { workflowId?: string; label?: string | null }) => void;
  onRemoveAction: (index: number) => void;
}

type InspectorTab = 'settings' | 'style';

export function InspectorPane(props: InspectorPaneProps) {
  const { t } = useI18n('entities');
  const { body, entityTypeId, selection, findings } = props;
  /*
    The active tab is held WITH the section it belongs to, the same trick `GroupControls`
    uses for its armed confirm. A bare `useState<InspectorTab>` kept "Style" selected while
    the selection moved to a section with no presets, so the pane opened on a panel saying
    "no style presets" for a section whose Settings the author had just clicked to reach.
    Keying it on the id makes "the tab for the section I am looking at" DERIVED, so a new
    selection resets to Settings with no effect and no extra render.
  */
  const [tabFor, setTabFor] = useState<{ sectionId: string; tab: InspectorTab } | null>(null);

  const section = selection.kind === 'section' ? sectionById(body, selection.sectionId) : undefined;
  const tab = tabFor !== null && tabFor.sectionId === section?.id ? tabFor.tab : 'settings';

  const needsNamespaces = section !== undefined && NAMESPACE_COMPONENTS.has(section.component);
  const needsFields =
    selection.kind === 'header' || (section !== undefined && hasBindings(section.component));
  /*
    The relationship catalogue has three readers: the profile form, the direction hint, and
    the view-scope allow-list. Nothing else in the pane needs it, and nothing outside the
    pane has already fetched it.
  */
  const needsRelationshipTypes =
    selection.kind === 'view' ||
    (section !== undefined &&
      (readsRelationshipProfile(section.component) || DIRECTION_COMPONENTS.has(section.component)));

  const { data: capabilities } = useEffectiveCapabilities({ enabled: needsFields });
  const { data: namespaces } = useEntityNamespaces({ enabled: needsNamespaces });
  const { data: relationshipTypes } = useRelationshipTypes({ enabled: needsRelationshipTypes });
  // The Presentation Block is read by the header form alone — it is what the provenance
  // tags on the identity bindings resolve against.
  const { data: entityTypes } = useEntityTypes({ enabled: selection.kind === 'header' });
  const presentation = entityTypes?.find((type) => type.id === entityTypeId)?.presentation;

  const showTabs = selection.kind === 'section';

  return (
    <aside
      className="flex w-[280px] shrink-0 flex-col border-l border-[var(--surface-border)] surface-backdrop"
      aria-label={t('VIEW_BUILDER.INSPECTOR.TITLE')}
      data-testid="builder-inspector"
    >
      <div className="border-b border-[var(--surface-border)] px-3.5 py-2">
        <h2 className="text-[10.5px] font-extrabold uppercase tracking-[0.08em] text-text">
          {t('VIEW_BUILDER.INSPECTOR.TITLE')}
        </h2>
        <p className="text-micro-1 text-ev-micro-muted" data-testid="inspector-subject">
          {subjectLabel(body, selection, t)}
        </p>
      </div>

      {showTabs && section !== undefined ? (
        /*
          The RAC `Tabs` primitive, not hand-rolled `role="tab"` buttons. The first version
          set the roles by hand and stopped there — no `aria-controls`, no `id` on the panel,
          no `role="tabpanel"`, no roving tabIndex and no arrow keys — which is a tablist that
          announces a contract it does not keep. RAC wires all of it, and the panel below is a
          real `TabPanel` rather than a sibling div that happens to change.
        */
        <Tabs
          selectedKey={tab}
          onSelectionChange={(key) =>
            setTabFor({ sectionId: section.id, tab: key === 'style' ? 'style' : 'settings' })
          }
          className="flex min-h-0 flex-1 flex-col"
        >
          <TabList
            aria-label={t('VIEW_BUILDER.INSPECTOR.TABS_LABEL')}
            className="shrink-0 gap-1 px-3.5"
            data-testid="inspector-tabs"
          >
            {(['settings', 'style'] as const).map((id) => (
              <Tab key={id} id={id} data-testid={`inspector-tab-${id}`}>
                {/*
                  The micro type scale rides on a child element, not on the Tab's own
                  className: the primitive composes classes with `clsx`, so a `text-micro-1`
                  passed alongside its `text-sm` is two font sizes on one element and the
                  winner is decided by stylesheet order rather than by this file.
                */}
                <span className="text-micro-2 font-extrabold uppercase">
                  {t(`VIEW_BUILDER.INSPECTOR.TAB_${id.toUpperCase()}`)}
                </span>
              </Tab>
            ))}
          </TabList>
          <TabPanel id="settings" className="flex-1 space-y-4 overflow-y-auto px-3.5 py-3">
            <SectionSettings {...props} section={section} />
            <BindingsGroup
              section={section}
              entityTypeId={entityTypeId}
              capabilities={capabilities}
              namespaces={namespaces ?? null}
              relationshipTypes={relationshipTypes}
              onSetBinding={props.onSetBinding}
            />
            {/*
              No gate here: `RelationshipProfileGroup` refuses a component that does not
              read a profile, and one rule with two enforcement points is one rule that can
              disagree with itself. The group owns it. Same for the help block below.
            */}
            <RelationshipProfileGroup
              section={section}
              entityTypeId={entityTypeId}
              capabilities={capabilities}
              relationshipTypes={relationshipTypes}
              findings={selectionFindings(body, selection, findings)}
              onSetProfile={props.onSetProfile}
            />
            <HelpTextGroup section={section} onSetHelpText={props.onSetHelpText} />
            <LinkingGroup body={body} section={section} onSetLinking={props.onSetLinking} />
            <EditingGroup section={section} onSetInlineEditing={props.onSetInlineEditing} />
            <EmptyHandlingGroup
              body={body}
              section={section}
              onSetEmptyFlag={props.onSetEmptyFlag}
            />
            <ActionsGroup
              body={body}
              scope={{
                kind: 'section',
                sectionId: section.id,
                component: section.component,
              }}
              onAddAction={props.onAddAction}
              onSetAction={props.onSetAction}
              onRemoveAction={props.onRemoveAction}
            />
            <FindingsList findings={selectionFindings(body, selection, findings)} />
          </TabPanel>
          <TabPanel id="style" className="flex-1 space-y-4 overflow-y-auto px-3.5 py-3">
            <StyleGroup section={section} onSetStyle={props.onSetStyle} />
          </TabPanel>
        </Tabs>
      ) : null}

      <div
        className={clsx(
          'flex-1 space-y-4 overflow-y-auto px-3.5 py-3',
          // The section scope draws its own scroller inside the tab panels; rendering a
          // second empty one here would put a stray 1fr track under them.
          showTabs && 'hidden'
        )}
      >
        {selection.kind === 'group' ? <GroupControls {...props} /> : null}

        {selection.kind === 'view' ? (
          <>
            <ViewSettings
              body={body}
              relationshipTypes={relationshipTypes}
              onSetArrangement={props.onSetArrangement}
              onSetGraph={props.onSetGraph}
              onCreateGroup={props.onCreateGroup}
              onSetSectionDefault={props.onSetSectionDefault}
              onSetPageColumns={props.onSetPageColumns}
            />
            {/* The AI run's provenance, PRE-PUBLISH, where the author reviewing a
                generated page is actually looking. Under the view (document) scope because it
                describes the whole page. */}
            {props.generation ? (
              <div
                className="rounded-xl border border-[var(--surface-border)] p-3"
                data-testid="inspector-provenance"
              >
                <h4 className="text-[10px] font-bold uppercase tracking-[0.09em] text-[var(--color-text-secondary)]">
                  {t('VIEW_BUILDER.PROVENANCE.TITLE')}
                </h4>
                <div className="mt-2">
                  <GenerationProvenancePanel provenance={props.generation} />
                </div>
              </div>
            ) : null}
          </>
        ) : null}

        {selection.kind === 'header' ? (
          <>
            <HeaderSettings
              body={body}
              entityTypeId={entityTypeId}
              capabilities={capabilities}
              presentation={presentation}
              onSetHeaderBinding={props.onSetHeaderBinding}
              onSetHeaderList={props.onSetHeaderList}
              onSetHeaderAspect={props.onSetHeaderAspect}
              onSetHeaderMediaSize={props.onSetHeaderMediaSize}
              onSetHeaderFlag={props.onSetHeaderFlag}
            />
            <ActionsGroup
              body={body}
              scope={{ kind: 'header' }}
              onAddAction={props.onAddAction}
              onSetAction={props.onSetAction}
              onRemoveAction={props.onRemoveAction}
            />
            <Hint testId="inspector-header-note">{t('VIEW_BUILDER.INSPECTOR.HEADER_NOTE')}</Hint>
          </>
        ) : null}

        {showTabs ? null : <FindingsList findings={selectionFindings(body, selection, findings)} />}
      </div>
    </aside>
  );
}

/**
 * The `help-block`'s own content — the one component whose CONTENT is authored here.
 *
 * Every other component in the contract reads its content from bindings over the entity's
 * fields. A help block has none: its text is written by the author, which is why the schema
 * carries `helpText` and fences it to this component with an `if/then`.
 *
 * Without this group the block was unauthorable from the editor that owns it — the renderer's
 * own unbound state tells the reader to "write it in the view builder", pointing at a form
 * that did not exist. The body is required by the contract, so clearing it removes the key
 * and returns the section to that unbound state rather than saving an empty block.
 */
function HelpTextGroup({
  section,
  onSetHelpText,
}: {
  section: ViewSectionDefinition;
  onSetHelpText: (
    sectionId: string,
    patch: { title?: string | null; body?: string | null }
  ) => void;
}) {
  const { t } = useI18n('entities');
  if (!readsHelpText(section.component)) return null;
  const help = section.helpText;
  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.HELP_GROUP')}>
      <Input
        label={t('VIEW_BUILDER.INSPECTOR.HELP_TITLE_FIELD')}
        value={help?.title ?? ''}
        onChange={(value: string) => onSetHelpText(section.id, { title: value })}
        data-testid="inspector-help-title"
      />
      <div data-testid="inspector-help-body-field">
        <TextArea
          label={t('VIEW_BUILDER.INSPECTOR.HELP_BODY_FIELD')}
          value={help?.body ?? ''}
          onChange={(value: string) => onSetHelpText(section.id, { body: value })}
          rows={4}
          /*
            LINKED, not merely adjacent. `TextArea` spreads onto RAC's TextField, which
            forwards `aria-describedby` onto the control — so the constraint below is read out
            with the field instead of being a sentence a screen reader passes on its way past.
            The Select-based groups cannot do this: that primitive's prop interface is closed
            and drops the attribute, which is the same gap as its missing clear.
          */
          aria-describedby={`${HELP_NOTE_ID}-${section.id}`}
        />
      </div>
      {/*
        Two facts an author cannot see from the form: the body is what makes the block exist
        at all, and the text is escaped at the component boundary — so markup typed here
        renders as the characters typed, which is the answer to "why is my <b> showing".
      */}
      <Hint testId="inspector-help-body-note" id={`${HELP_NOTE_ID}-${section.id}`}>
        {help?.body === undefined || help.body.trim() === ''
          ? t('VIEW_BUILDER.INSPECTOR.HELP_UNBOUND')
          : t('VIEW_BUILDER.INSPECTOR.HELP_ESCAPED')}
      </Hint>
    </Group>
  );
}

/** Prefix for the help-body note's id — suffixed with the section id, which is unique. */
const HELP_NOTE_ID = 'inspector-help-note';

function subjectLabel(
  body: ViewDefinitionBody,
  selection: Selection,
  t: (key: string, vars?: Record<string, unknown>) => string
): string {
  if (selection.kind === 'header') return t('VIEW_BUILDER.CANVAS.HEADER');
  if (selection.kind === 'view') return t('VIEW_BUILDER.INSPECTOR.SUBJECT_VIEW');
  if (selection.kind === 'group') {
    const group = groupsOf(body).find((candidate) => candidate.id === selection.groupId);
    return group?.label ?? selection.groupId;
  }
  const section = sectionById(body, selection.sectionId);
  if (!section) return selection.sectionId;
  const label = section.label || t(componentLabelKey(section.component));
  return isVisible(section)
    ? t('VIEW_BUILDER.INSPECTOR.SUBJECT_SECTION', { label })
    : t('VIEW_BUILDER.INSPECTOR.SUBJECT_SECTION_HIDDEN', { label });
}

function selectionFindings(
  body: ViewDefinitionBody,
  selection: Selection,
  findings: FindingsReport
): AnchoredFinding[] {
  if (selection.kind === 'header') return findingsForHeader(findings);
  if (selection.kind === 'section') {
    const index = sectionsOf(body).findIndex((section) => section.id === selection.sectionId);
    return index < 0 ? [] : findingsForSection(findings, index);
  }
  if (selection.kind === 'view') {
    return [...findings.blocking, ...findings.warnings].filter(
      (finding) => finding.anchor.kind === 'view'
    );
  }
  return [];
}

/** The composition controls: what it shows and where it sits. */
const zoneFromKey = (key: unknown): ViewZone => (key === 'b' || key === 'c' ? key : 'a');

const spanFromKey = (key: unknown): ViewSpan => (key === '3' ? 3 : key === '2' ? 2 : 1);

function SectionSettings({
  body,
  section,
  onSetLabel,
  onToggleVisible,
  onSetRail,
  onSetGroup,
  onSetZone,
  onSetSpan,
}: InspectorPaneProps & { section: ViewSectionDefinition }) {
  const { t } = useI18n('entities');
  const rail = isRailPlacement(section.placement);
  const groups = groupsOf(body);
  // The columns THIS section's region has: the Column and Width choices are exactly those.
  const preset = laneColumnsOf(body, groupOf(section));
  const columns = columnCount(preset);

  return (
    <>
      <Group title={t('VIEW_BUILDER.INSPECTOR.SECTION_GROUP')}>
        <Input
          label={t('VIEW_BUILDER.INSPECTOR.LABEL_FIELD')}
          value={section.label ?? ''}
          onChange={(value: string) => onSetLabel(section.id, value)}
          data-testid="inspector-label"
        />
        <Switch
          isSelected={isVisible(section)}
          onChange={() => onToggleVisible(section.id)}
          data-testid="inspector-visible"
        >
          {t('VIEW_BUILDER.INSPECTOR.SHOW_SECTION')}
        </Switch>
        <Hint>{t('VIEW_BUILDER.INSPECTOR.SHOW_SECTION_HINT')}</Hint>
      </Group>

      <Group title={t('VIEW_BUILDER.INSPECTOR.LAYOUT_GROUP')}>
        <Switch
          isSelected={rail}
          onChange={(isSelected: boolean) => onSetRail(section.id, isSelected)}
          data-testid="inspector-rail"
        >
          {t('VIEW_BUILDER.INSPECTOR.IN_RAIL')}
        </Switch>
        {rail ? (
          <Hint>{t('VIEW_BUILDER.INSPECTOR.RAIL_HINT')}</Hint>
        ) : (
          <>
            {groups.length > 0 ? (
              /*
                `selectedKey` is the section's REAL group, or nothing. Defaulting the
                display to the first band would report a placement the document does not
                hold. And a `null` key — which the primitive can deliver — is passed
                through as `null` rather than stringified: `String(null)` is `"null"`,
                a group id no view declares, which the model would have written verbatim
                and the renderer could not draw.
              */
              <Select
                label={t('VIEW_BUILDER.INSPECTOR.GROUP_FIELD')}
                items={groups.map((group) => ({ id: group.id, label: group.label }))}
                selectedKey={groupOf(section) ?? undefined}
                onSelectionChange={(key) =>
                  onSetGroup(section.id, key == null ? null : String(key))
                }
              >
                {(item: { id: string; label: string }) => (
                  <SelectItem id={item.id}>{item.label}</SelectItem>
                )}
              </Select>
            ) : null}
            {columns > 1 ? (
              <>
                <Select
                  label={t('VIEW_BUILDER.INSPECTOR.ZONE_FIELD')}
                  items={zonesOf(preset).map((zone) => ({
                    id: zone,
                    label: t(`VIEW_BUILDER.INSPECTOR.ZONE_${zone.toUpperCase()}`),
                  }))}
                  selectedKey={effectiveZone(section, preset)}
                  onSelectionChange={(key) => onSetZone(section.id, zoneFromKey(key))}
                  data-testid="inspector-zone"
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
                <Select
                  label={t('VIEW_BUILDER.INSPECTOR.SPAN_FIELD')}
                  items={Array.from({ length: columns }, (_, index) => ({
                    id: String(index + 1),
                    label: t(`VIEW_BUILDER.INSPECTOR.SPAN_${index + 1}`),
                  }))}
                  selectedKey={String(effectiveSpan(section, preset))}
                  onSelectionChange={(key) => onSetSpan(section.id, spanFromKey(key))}
                  data-testid="inspector-span"
                >
                  {(item: { id: string; label: string }) => (
                    <SelectItem id={item.id}>{item.label}</SelectItem>
                  )}
                </Select>
              </>
            ) : null}
            <Hint>{t('VIEW_BUILDER.INSPECTOR.ZONE_HINT')}</Hint>
          </>
        )}
      </Group>
    </>
  );
}

/**
 * The Linking group — the `linking` toggle.
 *
 * Offered only where something reads it: a component on the link bus
 * (`readsLinking`) that has a relationship profile, because the link key IS the profile's
 * `(relationshipType, direction)` — a section with no relationship is never on the bus,
 * so a toggle there would change nothing.
 *
 * The hint names the PEERS by relationship type: the other linkable sections in this view
 * bound to the same relationship. Direction is derived at render from the page type, so
 * two peers on opposite directions would not actually link; that is the rare case and the
 * hint stays a by-type count rather than re-deriving the renderer's direction here.
 */
function LinkingGroup({
  body,
  section,
  onSetLinking,
}: {
  body: ViewDefinitionBody;
  section: ViewSectionDefinition;
  onSetLinking: (sectionId: string, enabled: boolean) => void;
}) {
  const { t } = useI18n('entities');
  const relationshipType = section.relationshipProfile?.relationshipType;
  if (!readsLinking(section.component) || !relationshipType) return null;
  const peers = sectionsOf(body).filter(
    (other) =>
      other.id !== section.id &&
      readsLinking(other.component) &&
      other.relationshipProfile?.relationshipType === relationshipType
  ).length;
  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.LINKING_GROUP')} testId="inspector-linking-group">
      <Switch
        isSelected={section.linking !== false}
        onChange={(isSelected: boolean) => onSetLinking(section.id, isSelected)}
        data-testid="inspector-linking"
      >
        {t('VIEW_BUILDER.INSPECTOR.LINKING_TOGGLE')}
      </Switch>
      <Hint testId="inspector-linking-note">
        {peers > 0
          ? t('VIEW_BUILDER.INSPECTOR.LINKING_PEERS', { count: peers })
          : t('VIEW_BUILDER.INSPECTOR.LINKING_NO_PEERS')}
      </Hint>
    </Group>
  );
}

/**
 * The Editing group — offered only where something reads it.
 *
 * `inlineEditing` is consumed by the metadata renderers alone, and there is no inert-config
 * rule for it, so `inlineEditing: true` on a gallery would validate clean and do nothing.
 * A toggle there would be a control with no effect, so the group says which components
 * offer editing instead of pretending every one does.
 */
function EditingGroup({
  section,
  onSetInlineEditing,
}: {
  section: ViewSectionDefinition;
  onSetInlineEditing: (sectionId: string, enabled: boolean) => void;
}) {
  const { t } = useI18n('entities');
  if (!EDITABLE_COMPONENTS.has(section.component)) return null;
  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.EDITING_GROUP')}>
      <Switch
        isSelected={section.inlineEditing === true}
        onChange={(isSelected: boolean) => onSetInlineEditing(section.id, isSelected)}
        data-testid="inspector-inline-editing"
      >
        {t('VIEW_BUILDER.INSPECTOR.INLINE_EDITING')}
      </Switch>
      {/*
        Said plainly, because the toggle grants nothing on its own: the reader also needs a
        governed namespace and a server-evaluated per-field capability. An author who turns
        this on and sees no pencil has not hit a bug.
      */}
      <Hint testId="inspector-inline-editing-note">
        {t('VIEW_BUILDER.INSPECTOR.INLINE_EDITING_HINT')}
      </Hint>
    </Group>
  );
}

/**
 * The empty-handling group: two three-way choices, each offered only where the component
 * honours it (the same set the server holds to inert-configuration rule ENTITYVIEW-012).
 *
 * "Page default" is the property being ABSENT from the section, so the choice reads the RAW
 * value, not the resolved one, and its label names what the page default currently means.
 */
function EmptyHandlingGroup({
  body,
  section,
  onSetEmptyFlag,
}: {
  body: ViewDefinitionBody;
  section: ViewSectionDefinition;
  onSetEmptyFlag: (sectionId: string, flag: SectionEmptyFlag, value: boolean | null) => void;
}) {
  const { t } = useI18n('entities');
  const offersFields = HIDE_EMPTY_FIELDS_COMPONENTS.has(section.component);
  const offersSection = HIDE_WHEN_EMPTY_COMPONENTS.has(section.component);
  if (!offersFields && !offersSection) return null;
  const effectiveDefault = resolveSectionFlags({}, body.sectionDefaults);
  const choices = (flag: SectionEmptyFlag) => [
    {
      id: 'default',
      label: t('VIEW_BUILDER.INSPECTOR.EMPTY_PAGE_DEFAULT', {
        state: effectiveDefault[flag]
          ? t('VIEW_BUILDER.INSPECTOR.EMPTY_ON')
          : t('VIEW_BUILDER.INSPECTOR.EMPTY_OFF'),
      }),
    },
    { id: 'on', label: t('VIEW_BUILDER.INSPECTOR.EMPTY_ON') },
    { id: 'off', label: t('VIEW_BUILDER.INSPECTOR.EMPTY_OFF') },
  ];
  const choiceOf = (flag: SectionEmptyFlag): string => {
    const raw = section[flag];
    return raw === true ? 'on' : raw === false ? 'off' : 'default';
  };
  const valueOf = (key: string | null): boolean | null =>
    key === 'on' ? true : key === 'off' ? false : null;
  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.EMPTY_GROUP')} testId="inspector-empty-group">
      {offersFields ? (
        <>
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.HIDE_EMPTY_FIELDS_FIELD')}
            items={choices('hideEmptyFields')}
            value={choiceOf('hideEmptyFields')}
            onChange={(key) => onSetEmptyFlag(section.id, 'hideEmptyFields', valueOf(key))}
            testId="inspector-hide-empty-fields"
            clearable={false}
          />
          <Hint testId="inspector-hide-empty-fields-note">
            {t('VIEW_BUILDER.INSPECTOR.HIDE_EMPTY_FIELDS_HINT')}
          </Hint>
        </>
      ) : null}
      {offersSection ? (
        <>
          <SelectField
            label={t('VIEW_BUILDER.INSPECTOR.HIDE_WHEN_EMPTY_FIELD')}
            items={choices('hideWhenEmpty')}
            value={choiceOf('hideWhenEmpty')}
            onChange={(key) => onSetEmptyFlag(section.id, 'hideWhenEmpty', valueOf(key))}
            testId="inspector-hide-when-empty"
            clearable={false}
          />
          <Hint testId="inspector-hide-when-empty-note">
            {t('VIEW_BUILDER.INSPECTOR.HIDE_WHEN_EMPTY_HINT')}
          </Hint>
        </>
      ) : null}
    </Group>
  );
}

function GroupControls({
  body,
  selection,
  onRenameGroup,
  onDeleteGroup,
  onSetGroupColumns,
}: InspectorPaneProps) {
  const { t } = useI18n('entities');
  /*
    The armed confirm is held as the GROUP ID it belongs to, not as a boolean.
    A boolean would need an effect to clear it when the selection moves — and a
    `setState` inside an effect is both a lint error here and an extra render. Keyed on
    the id, "armed for the group I am looking at" is derived, so selecting another band
    disarms with no code at all.
  */
  const [armedFor, setArmedFor] = useState<string | null>(null);
  if (selection.kind !== 'group') return null;
  const groups = groupsOf(body);
  const group = groups.find((candidate) => candidate.id === selection.groupId);
  if (!group) return null;

  /*
    Where the members go, said accurately.

    Deleting a band never deletes its content, but WHERE the content lands depends on
    which band it is: the first merges FORWARD (it has no band above), the last ungroups
    the whole view, and everything else merges into the band above. The first version of
    this hint claimed "the group above" in all three cases, which is wrong in two of them
    — and a hint that misdescribes a destructive operation is worse than none.
  */
  const index = groups.findIndex((candidate) => candidate.id === group.id);
  const heir = groups.length === 1 ? null : (groups[index - 1] ?? groups[index + 1]);
  const hint =
    heir === null
      ? t('VIEW_BUILDER.INSPECTOR.DELETE_GROUP_HINT_UNGROUPS')
      : t('VIEW_BUILDER.INSPECTOR.DELETE_GROUP_HINT_MERGES', { group: heir.label });

  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.GROUP_GROUP')}>
      <Input
        label={t('VIEW_BUILDER.INSPECTOR.GROUP_LABEL_FIELD')}
        value={group.label}
        onChange={(value: string) => onRenameGroup(group.id, value)}
        data-testid="inspector-group-label"
      />
      <ColumnsPicker
        value={laneColumnsOf(body, group.id)}
        onChange={(columns) => onSetGroupColumns(group.id, columns)}
        testId="inspector-group-columns"
      />
      {/* Two steps, like the section delete: the same consequence deserves the same gate. */}
      {armedFor === group.id ? (
        <div className="flex items-center gap-1.5">
          <Button
            variant="ghost"
            onPress={() => {
              setArmedFor(null);
              onDeleteGroup(group.id);
            }}
            data-testid="inspector-confirm-delete-group"
          >
            {t('VIEW_BUILDER.INSPECTOR.DELETE_GROUP_CONFIRM')}
          </Button>
          <Button
            variant="ghost"
            onPress={() => setArmedFor(null)}
            data-testid="inspector-cancel-delete-group"
          >
            {t('VIEW_BUILDER.SECTION.DELETE_CANCEL')}
          </Button>
        </div>
      ) : (
        <Button
          variant="ghost"
          onPress={() => setArmedFor(group.id)}
          data-testid="inspector-delete-group"
        >
          {t('VIEW_BUILDER.INSPECTOR.DELETE_GROUP')}
        </Button>
      )}
      <Hint testId="inspector-delete-group-hint">{hint}</Hint>
    </Group>
  );
}

/** The inspector half of that rule: the same findings, named by control. */
function FindingsList({ findings }: { findings: AnchoredFinding[] }) {
  const { t } = useI18n('entities');
  if (findings.length === 0) return null;
  return (
    <Group title={t('VIEW_BUILDER.INSPECTOR.ISSUES_GROUP')}>
      <ul className="space-y-1.5" data-testid="inspector-findings">
        {findings.map((finding) => {
          const path = inspectorPathForFinding(finding);
          return (
            <li
              // Code + field + rule: two rules can flag the same field with the same
              // envelope code, and a colliding key drops one of the two from the list.
              key={`${finding.code}-${finding.field}-${finding.rule}`}
              className={clsx(
                'rounded border p-2 text-[10px]',
                finding.severity === 'blocking'
                  ? 'border-status-error-text bg-status-error-bg text-status-error-text'
                  : 'border-[var(--surface-border)] bg-[var(--surface-bg)] text-text-secondary'
              )}
              data-testid={`inspector-finding-${finding.code}`}
            >
              <p className="font-mono text-micro-2 uppercase">
                {finding.code}
                {path === null ? null : ` · ${path}`}
              </p>
              <p>{finding.message}</p>
            </li>
          );
        })}
      </ul>
    </Group>
  );
}
