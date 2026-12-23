/**
 * The canvas: the composition, drawn through the same layout algebra a reader gets.
 *
 * ## Every arrangement it can produce is one the renderer can render
 *
 * The canvas does not lay sections out. It calls `partitionSections()` — the renderer's
 * own function — and draws what comes back: the rail, the leading flow, one band per
 * group, then the trailing flow. So "every producible arrangement is a valid
 * layout-container arrangement" is not a property this component maintains; it is a
 * property it cannot violate, because there is no code here that positions anything.
 * Freeform placement is unreachable for the same reason: nothing accepts coordinates.
 *
 * ## Drop targets are the gaps, not the sections
 *
 * A drop between two sections is unambiguous; a drop ON a section would have to guess
 * before/after from pointer geometry, which is exactly the guess that makes a builder
 * feel unpredictable. So every gap is a `useDroppable` with the index it inserts at, and
 * the add zone at the end is the last one.
 */

import { useDroppable } from '@dnd-kit/core';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import {
  AUTHORING_GAP_CLASS,
  ViewSurfaceProvider,
  columnCount,
  effectiveZone,
  isGraphLauncherEnabledFor,
  partitionSections,
  resolveArrangement,
  zonesOf,
  type SectionBand,
  type ViewColumns,
  type ViewDefinitionBody,
  type ViewSectionDefinition,
} from '@/features/entities/view-renderer';
import { DEVICE_WIDTHS, type DeviceKind, type Selection } from '../store';
import { findingsForHeader, findingsForSection, type FindingsReport } from '../model/findings';
import { groupsOf, laneColumnsOf, lanePresetOf, sectionsOf } from '../model/composition';
import { dropSlotId, type DropSlot } from '../model/dropTargets';
import { CanvasSection } from './CanvasSection';

/** Decorative, never copy: not translated, and `aria-hidden` at its use site. */
const PLUS_GLYPH = '\uFF0B';

export interface CompositionCanvasProps {
  body: ViewDefinitionBody;
  device: DeviceKind;
  selection: Selection;
  findings: FindingsReport;
  confirmingDeleteFor: string | null;
  onSelect: (selection: Selection) => void;
  onMove: (sectionId: string, direction: -1 | 1) => void;
  onDuplicate: (sectionId: string) => void;
  onToggleVisible: (sectionId: string) => void;
  onArmDelete: (sectionId: string | null) => void;
  onConfirmDelete: (sectionId: string) => void;
}

export function CompositionCanvas({
  body,
  device,
  selection,
  findings,
  confirmingDeleteFor,
  onSelect,
  onMove,
  onDuplicate,
  onToggleVisible,
  onArmDelete,
  onConfirmDelete,
}: CompositionCanvasProps) {
  const { t } = useI18n('entities');
  const sections = sectionsOf(body);
  const arrangement = resolveArrangement(body);
  /*
    Hidden sections are DRAWN here, dimmed and chipped, unlike on a reader's page.
    Filtering them out would make a hidden section unreachable the moment the author
    selected something else: nothing else in this story lists them, so the un-hide
    control would exist only in the one render where it was still selected. The chip
    and the dim say which they are; the budget still does not count them.
  */
  const partition = partitionSections(sections, body.groups, arrangement);
  /*
    Every non-rail section that is not in a declared band, in definition order —
    `partitionSections` splits those across `leading` and `ungrouped` for a reader's
    zone grid, but they are ONE lane for authoring, and treating them as two is what
    made the last flow gap collide with the add zone.
  */
  const flow = [...partition.leading, ...partition.ungrouped].sort(
    (a, b) => sections.indexOf(a) - sections.indexOf(b)
  );
  /*
    Declared groups, INCLUDING the empty ones. `partitionSections` drops an empty band
    because a reader must never see an empty heading; an author must, because the first
    "＋ New group" deliberately creates one and there is nothing else in this story that
    can reach it again.
  */
  const bands: SectionBand[] = groupsOf(body).map((group) => ({
    group,
    sections: partition.bands.find((band) => band.group.id === group.id)?.sections ?? [],
  }));

  /** A section's index in the DEFINITION — what a finding's `field` path names. */
  const indexOf = (section: ViewSectionDefinition) =>
    sections.findIndex((candidate) => candidate.id === section.id);

  const renderSection = (section: ViewSectionDefinition, lane: ViewSectionDefinition[]) => {
    const index = indexOf(section);
    const positionInLane = lane.findIndex((candidate) => candidate.id === section.id);
    return (
      <CanvasSection
        key={section.id}
        section={section}
        index={index}
        columns={lanePresetOf(body, section)}
        selected={selection.kind === 'section' && selection.sectionId === section.id}
        findings={findingsForSection(findings, index)}
        confirmingDelete={confirmingDeleteFor === section.id}
        canMoveUp={positionInLane > 0}
        canMoveDown={positionInLane < lane.length - 1}
        onSelect={() => onSelect({ kind: 'section', sectionId: section.id })}
        onMove={(direction) => onMove(section.id, direction)}
        onDuplicate={() => onDuplicate(section.id)}
        onToggleVisible={() => onToggleVisible(section.id)}
        onArmDelete={() => onArmDelete(section.id)}
        onConfirmDelete={() => onConfirmDelete(section.id)}
        onCancelDelete={() => onArmDelete(null)}
      />
    );
  };

  const headerFindings = findingsForHeader(findings);

  return (
    /*
      An AUTHORING surface, not the inert default.

      `launcherSection` is read from the definition through the reader's own gate, so a
      placed graph launcher draws its designed strip on the canvas instead of the
      "not placed" gap block it drew outside any provider — the one case where the canvas
      was showing the author the opposite of what their definition says. `available` is
      `false`: there is no graph modal to open here, and the launcher renders its button
      only when there is, so nothing dead appears. The other three surfaces are no-ops
      for the same reason.
    */
    <ViewSurfaceProvider
      openVersionHistory={noop}
      openAssetPicker={noop}
      openLinkRelationship={noop}
      openGraph={noop}
      graphLaunch={{ launcherSection: isGraphLauncherEnabledFor(body), available: false }}
      /*
        Inert. This canvas passes `entityId: ''` to hold every section hook closed and passes
        no summary at all, so no slot is ever offered and nothing can call this — it is here
        because `ViewSurface` requires it, and a no-op is the honest value for a surface that
        renders structure rather than a page.
      */
      launchWorkflow={() => {}}
    >
      <div className="flex-1 overflow-y-auto px-5 pb-8 pt-4" data-testid="builder-canvas-scroller">
        {/*
        The recessed page frame. Its width IS the device toggle — an inline style because
        the three widths are data, not a class each.
      */}
        <div
          className="mx-auto rounded-[14px] border border-[var(--surface-border)] bg-[var(--surface-bg)] px-4 pb-5 pt-3.5"
          style={{ maxWidth: DEVICE_WIDTHS[device] }}
          data-testid="builder-page-frame"
          data-device={device}
        >
          <HeaderBlock
            selected={selection.kind === 'header'}
            issueCount={headerFindings.filter((finding) => finding.severity === 'blocking').length}
            title={body.header?.titleBinding ?? null}
            onSelect={() => onSelect({ kind: 'header' })}
          />

          {partition.rail.length > 0 ? (
            <section className="mt-3" aria-label={t('VIEW_BUILDER.CANVAS.RAIL')}>
              <LaneLabel>{t('VIEW_BUILDER.CANVAS.RAIL')}</LaneLabel>
              {partition.rail.map((section) => renderSection(section, partition.rail))}
            </section>
          ) : null}

          <div className="mt-3 space-y-2">
            {/* The groupless flow: its own column grid when its preset has several columns. */}
            {flow.length > 0 ? (
              <LaneSections
                sections={flow}
                groupId={null}
                columns={laneColumnsOf(body, null)}
                renderSection={renderSection}
              />
            ) : null}

            {bands.map((band) => (
              <BandBlock
                key={band.group.id}
                band={band}
                selected={selection.kind === 'group' && selection.groupId === band.group.id}
                onSelect={() => onSelect({ kind: 'group', groupId: band.group.id })}
                renderSection={renderSection}
                columns={laneColumnsOf(body, band.group.id)}
              />
            ))}

            <AddZone />
          </div>
        </div>
      </div>
    </ViewSurfaceProvider>
  );
}

/** The canvas has no page-level surfaces to open. Named so the intent is not a lambda. */
const noop = () => {};

/**
 * The gap that inserts BEFORE a section, plus the section.
 *
 * Leading rather than trailing: a gap that names the section after it is unique for
 * every position, whereas "after A" and "before B" are two names for one place and the
 * duplicate ids that produced were silently dropped by dnd-kit's droppable map.
 */
function FlowSlot({
  section,
  node,
  isFirst,
}: {
  section: ViewSectionDefinition;
  node: React.ReactNode;
  isFirst: boolean;
}) {
  return (
    <>
      <DropGap slot={{ kind: 'before', sectionId: section.id }} decorative={!isFirst} />
      {node}
    </>
  );
}

/** The canvas's own literal grid templates (no safelist, so no template built from a variable). */
const CANVAS_GRID_CLASS: Record<ViewColumns, string> = {
  one: 'grid-cols-1',
  two: 'grid-cols-2',
  three: 'grid-cols-3',
  'wide-left': 'grid-cols-[2fr_1fr]',
  'wide-right': 'grid-cols-[1fr_2fr]',
};

/**
 * One lane's sections: a plain list for a single-column lane, a column per zone otherwise.
 *
 * The columns are the region's preset as the page draws it (`effectiveZone`: a section whose
 * zone the preset lacks sits in the last column it has), so the canvas shows where a section
 * will land, and every column is its own drop target (`zone-end`) as well as each gap before a
 * section (which joins that section's column). A column's move up/down steps within the column,
 * which is the vertical list the author sees; changing a section's column is the inspector's
 * Column control or a drag.
 */
function LaneSections({
  sections,
  groupId,
  columns,
  renderSection,
  laneLabel,
}: {
  sections: ViewSectionDefinition[];
  groupId: string | null;
  columns: ViewColumns;
  renderSection: (section: ViewSectionDefinition, lane: ViewSectionDefinition[]) => React.ReactNode;
  /** A band's name, for the screen-reader label of its drop targets. */
  laneLabel?: string;
}) {
  const { t } = useI18n('entities');
  const key = groupId ?? 'page';

  if (columnCount(columns) < 2) {
    return (
      <div className="space-y-2" data-testid={`canvas-lane-${key}`} data-columns={columns}>
        {sections.map((section, position) => (
          <FlowSlot
            key={section.id}
            section={section}
            node={renderSection(section, sections)}
            isFirst={position === 0}
          />
        ))}
        {/* The groupless flow's own tail. Absent in a grouped view, which has no such lane. */}
        <DropGap
          slot={{ kind: 'lane-end', groupId }}
          label={
            laneLabel === undefined
              ? undefined
              : t('VIEW_BUILDER.CANVAS.DROP_IN_GROUP', { group: laneLabel })
          }
          empty={laneLabel !== undefined && sections.length === 0}
        />
      </div>
    );
  }

  return (
    <div
      className={clsx('grid items-start gap-2', CANVAS_GRID_CLASS[columns])}
      data-testid={`canvas-lane-${key}`}
      data-columns={columns}
    >
      {zonesOf(columns).map((zone) => {
        const members = sections.filter((section) => effectiveZone(section, columns) === zone);
        const name = t('VIEW_BUILDER.CANVAS.COLUMN_NAME', { zone: zone.toUpperCase() });
        return (
          <div
            key={zone}
            className="min-w-0 space-y-2"
            data-testid={`canvas-column-${key}-${zone}`}
            role="group"
            aria-label={name}
          >
            <LaneLabel>{name}</LaneLabel>
            {members.map((section, position) => (
              <FlowSlot
                key={section.id}
                section={section}
                node={renderSection(section, members)}
                isFirst={position === 0}
              />
            ))}
            <DropGap
              slot={{ kind: 'zone-end', groupId, zone }}
              label={t('VIEW_BUILDER.CANVAS.DROP_IN_COLUMN', { zone: zone.toUpperCase() })}
              empty={members.length === 0}
            />
          </div>
        );
      })}
    </div>
  );
}

function BandBlock({
  band,
  selected,
  onSelect,
  renderSection,
  columns,
}: {
  band: SectionBand;
  selected: boolean;
  onSelect: () => void;
  renderSection: (section: ViewSectionDefinition, lane: ViewSectionDefinition[]) => React.ReactNode;
  columns: ViewColumns;
}) {
  const { t } = useI18n('entities');
  // A band whose label the author has cleared still needs a name here: an empty
  // `aria-label` names nothing, and the document keeps whatever they typed.
  const label =
    band.group.label.trim() === '' ? t('VIEW_BUILDER.CANVAS.UNTITLED_GROUP') : band.group.label;
  return (
    <section
      className={clsx(
        'rounded-xl border border-dashed p-2',
        selected ? 'border-[var(--ev-selection)]' : 'border-[var(--surface-border)]'
      )}
      aria-label={label}
      data-testid={`canvas-band-${band.group.id}`}
    >
      <Button
        variant="unstyled"
        onPress={onSelect}
        className="mb-1 text-micro-2 font-extrabold uppercase text-ev-micro-muted hover:text-text"
        aria-pressed={selected}
        data-testid={`canvas-band-chip-${band.group.id}`}
      >
        {label}
      </Button>
      <LaneSections
        sections={band.sections}
        groupId={band.group.id}
        columns={columns}
        renderSection={renderSection}
        laneLabel={label}
      />
    </section>
  );
}

/**
 * A gap between sections: a 10px strip that becomes a visible target while a drag is
 * over it. Rendered even when nothing is dragging, because a target that only exists
 * mid-drag cannot be measured by the collision detector on the first frame.
 *
 * `transition-colors` and a fixed height, not `transition-all` on a changing height:
 * animating a layout property on a dozen targets during a drag is the one thing the
 * performance rule names. The over state grows by `scale-y`, which is compositor-only.
 */
function DropGap({
  slot,
  label,
  decorative,
  empty,
}: {
  slot: DropSlot;
  label?: string;
  /** Purely visual duplicate of a neighbouring target — hidden from assistive tech. */
  decorative?: boolean;
  /** An empty band's only target, which needs to be visible without a drag. */
  empty?: boolean;
}) {
  const id = dropSlotId(slot);
  const { isOver, setNodeRef } = useDroppable({ id, data: slot });
  return (
    /*
      The HIT AREA is deliberately larger than the mark. A 10px strip is a poor pointer
      target, and the collision strategy asks which target the cursor is inside — so the
      droppable pads itself out with a matching negative margin, taking the target from 10px
      to ~34px while contributing exactly the same 10px to layout.
    */
    <div
      ref={setNodeRef}
      className={clsx('-my-3 py-3', empty && 'py-2')}
      data-testid={`canvas-drop-${id}`}
      data-over={isOver ? 'true' : undefined}
      aria-hidden={label === undefined || decorative ? 'true' : undefined}
      aria-label={decorative ? undefined : label}
    >
      <div
        className={clsx(
          'h-2.5 origin-center rounded border border-dashed transition-colors',
          empty ? 'h-6' : null,
          isOver
            ? 'scale-y-150 border-[var(--ev-selection)] bg-[color-mix(in_srgb,var(--ev-selection)_8%,transparent)]'
            : empty
              ? 'border-[var(--surface-border)]'
              : 'border-transparent'
        )}
      />
    </div>
  );
}

/** The end-of-composition drop target, which is also the empty-canvas guidance. */
function AddZone() {
  const { t } = useI18n('entities');
  const slot: DropSlot = { kind: 'end' };
  const { isOver, setNodeRef } = useDroppable({ id: dropSlotId(slot), data: slot });
  return (
    <div
      ref={setNodeRef}
      className={clsx(
        AUTHORING_GAP_CLASS,
        'text-center text-[10px] text-ev-micro-muted',
        isOver && 'border-[var(--ev-selection)] text-text'
      )}
      data-testid="canvas-add-zone"
      data-over={isOver ? 'true' : undefined}
    >
      <span aria-hidden="true">{PLUS_GLYPH}</span> {t('VIEW_BUILDER.CANVAS.ADD_ZONE')}
    </div>
  );
}

function LaneLabel({ children }: { children: React.ReactNode }) {
  return (
    <p className="mb-1 text-micro-2 font-extrabold uppercase text-ev-micro-muted">{children}</p>
  );
}

/**
 * The header's canvas chrome: SELECT-TO-CONFIGURE ONLY.
 *
 * No duplicate, no hide, no delete — the header is not a section, there is only ever one,
 * and it is never placed. DESIGN calls the mock's full header chrome a mock artifact, and
 * this is where that decision is enforced rather than described.
 */
function HeaderBlock({
  selected,
  issueCount,
  title,
  onSelect,
}: {
  selected: boolean;
  issueCount: number;
  title: string | null;
  onSelect: () => void;
}) {
  const { t } = useI18n('entities');
  return (
    <div
      className={clsx(
        'relative rounded-xl border-[1.5px] border-dashed p-3',
        selected
          ? 'border-[var(--ev-selection)] bg-[color-mix(in_srgb,var(--ev-selection)_5%,transparent)]'
          : 'border-transparent hover:border-[color-mix(in_srgb,var(--ev-selection)_35%,transparent)]'
      )}
      data-testid="canvas-header-block"
      data-selected={selected ? 'true' : undefined}
    >
      <div className="absolute -top-[11px] left-2.5 z-10 flex items-center gap-1">
        <Button
          variant="unstyled"
          onPress={onSelect}
          aria-pressed={selected}
          // Same reason as the section chip: a ring, not white ink on a non-text-clamped
          // accent fill.
          className={clsx(
            'rounded border bg-[var(--surface-bg)] px-1.5 py-0.5 text-micro-2 font-extrabold uppercase',
            selected
              ? 'border-[var(--ev-selection)] text-text'
              : 'border-[var(--surface-border)] text-ev-micro-muted'
          )}
          data-testid="canvas-header-chip"
        >
          {t('VIEW_BUILDER.CANVAS.HEADER')}
        </Button>
        {issueCount > 0 ? (
          <span
            className="rounded bg-status-error-bg px-1.5 py-0.5 text-micro-2 font-extrabold uppercase text-status-error-text"
            data-testid="canvas-header-error"
          >
            {t('VIEW_BUILDER.SECTION.ISSUE_CHIP', { count: issueCount })}
          </span>
        ) : null}
      </div>
      <p className="text-sm font-semibold text-text">{t('VIEW_BUILDER.CANVAS.HEADER')}</p>
      <p className="text-[10px] text-ev-micro-muted">
        {title === null
          ? t('VIEW_BUILDER.CANVAS.HEADER_UNBOUND')
          : t('VIEW_BUILDER.CANVAS.HEADER_TITLE_BINDING', { field: title })}
      </p>
    </div>
  );
}
