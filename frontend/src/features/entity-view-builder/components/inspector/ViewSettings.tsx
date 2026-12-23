/**
 * The view scope: arrangement, the jump-bar and budget readouts, groups, and the graph form.
 *
 * ## The arrangement switch is lossless, and the note says how
 *
 * Nothing is dropped in either direction. A `{rail: true}` placement in a `stacked` view is
 * inert but PERSISTED — the renderer keeps it in the leading flow and says so — and a
 * `zone` is only read by the stacked grid yet persists in both. So switching to `stacked`
 * and back returns the same document, and the note tells the author that rather than
 * leaving them to guess whether their rail survived.
 *
 * ## The graph form holds the rules rather than reporting them
 *
 * Two semantic rules govern this block, and both are enforced in the MODEL so the form
 * cannot produce a document the server refuses:
 *
 * - `ENTITYVIEW-015` — an enabled graph with no launch point is refused, so enabling turns
 *   the header action on rather than writing an unopenable graph.
 * - `ENTITYVIEW-014` — `defaultDepth` must be one of `allowedDepths`, so narrowing the
 *   allowed set moves the default to the nearest offered depth.
 *
 * The third rule (`launcherSection` on with no visible `graph-launcher` section) cannot be
 * fixed by the form — it needs a section on the canvas — so it is REPORTED here as the one
 * thing this pane can honestly say about it.
 *
 * The allow-list is populated from the relationship-type catalogue, which is the AC's
 * "registry-populated": a free-text list would let an author filter the graph to nothing
 * with a typo, and `ENTITYVIEW-019` would only tell them at save.
 */

import { useId } from 'react';
import { useI18n } from '@/i18n';
import { Button, Switch, ToggleButton } from '@/shared/components/ui/primitives';
import type {
  ViewArrangement,
  ViewColumns,
  ViewDefinitionBody,
} from '@/features/entities/view-renderer';
import { resolveArrangement, resolveSectionFlags } from '@/features/entities/view-renderer';
import type { RelationshipTypeOption } from '@/features/entities/api';
import {
  groupsOf,
  laneColumnsOf,
  sectionsOf,
  type SectionEmptyFlag,
} from '../../model/composition';
import { ColumnsPicker } from './ColumnsPicker';
import { arrangementLabelKey } from '../../model/labelKeys';
import { ControlLabel, Group, Hint, SelectField } from './InspectorControls';

/** The depths the contract admits (1..5). */
const DEPTHS = [1, 2, 3, 4, 5] as const;

export interface ViewSettingsProps {
  body: ViewDefinitionBody;
  relationshipTypes: RelationshipTypeOption[] | undefined;
  onSetArrangement: (arrangement: ViewArrangement) => void;
  onSetGraph: (patch: {
    enabled?: boolean;
    defaultDepth?: number | null;
    allowedDepths?: readonly number[] | null;
    relationshipTypeAllowList?: readonly string[] | null;
    launchPoints?: { headerAction?: boolean; launcherSection?: boolean };
  }) => void;
  onCreateGroup: () => void;
  onSetSectionDefault: (flag: SectionEmptyFlag, value: boolean | null) => void;
  onSetPageColumns: (columns: ViewColumns) => void;
}

export function ViewSettings({
  body,
  relationshipTypes,
  onSetArrangement,
  onSetGraph,
  onCreateGroup,
  onSetSectionDefault,
  onSetPageColumns,
}: ViewSettingsProps) {
  const { t } = useI18n('entities');
  const depthsLabelId = useId();
  const allowListLabelId = useId();
  const arrangement = resolveArrangement(body);
  const pageDefaults = resolveSectionFlags({}, body.sectionDefaults);
  // A switch that lands on the built-in value clears the key (see `setSectionDefault`).
  const BUILT_IN = resolveSectionFlags({});
  const groups = groupsOf(body);
  const graph = body.graph ?? {};
  const launch = graph.launchPoints ?? {};
  const allowed = graph.allowedDepths ?? [];
  const allowList = graph.relationshipTypeAllowList ?? [];
  const hasLauncherSection = sectionsOf(body).some(
    (section) => section.component === 'graph-launcher' && section.visible !== false
  );
  /*
    A launch point that is the ONLY one cannot be turned off: `setGraph` would synthesise it
    straight back to hold `ENTITYVIEW-015`, and a switch that flips back under the author's
    finger with no explanation is worse than one that says why it will not move.
  */
  const onlyHeaderLaunch = launch.headerAction === true && launch.launcherSection !== true;
  const onlySectionLaunch = launch.launcherSection === true && launch.headerAction !== true;

  return (
    <>
      <Group title={t('VIEW_BUILDER.INSPECTOR.VIEW_GROUP')}>
        <SelectField
          label={t('VIEW_BUILDER.INSPECTOR.ARRANGEMENT_FIELD')}
          items={(['rail', 'stacked'] as const).map((id) => ({
            id,
            label: t(arrangementLabelKey(id)),
          }))}
          value={arrangement}
          onChange={(key) => onSetArrangement(key === 'stacked' ? 'stacked' : 'rail')}
          testId="inspector-arrangement"
          /* Every view HAS an arrangement — absent resolves to `rail` — so there is no
             cleared state to offer, only the other choice. */
          clearable={false}
        />
        <Hint testId="inspector-arrangement-note">
          {arrangement === 'rail'
            ? t('VIEW_BUILDER.INSPECTOR.ARRANGEMENT_NOTE_RAIL')
            : t('VIEW_BUILDER.INSPECTOR.ARRANGEMENT_NOTE_STACKED')}
        </Hint>
        {/*
          The jump bar is not a control — it is a CONSEQUENCE of the bands, drawn only when
          the view groups its content. A readout is the honest form: an author who wants
          jump chips adds a group.
        */}
        <Hint testId="inspector-jump-bar-readout">
          {groups.length === 0
            ? t('VIEW_BUILDER.INSPECTOR.JUMP_BAR_NONE')
            : /* Just the labels — the string names no `{{count}}`, and passing one made this
                 read like a plural-aware key it is not. The count has its own readout below. */
              t('VIEW_BUILDER.INSPECTOR.JUMP_BAR_CHIPS', {
                labels: groups.map((group) => group.label || group.id).join(', '),
              })}
        </Hint>
        <Button variant="ghost" onPress={onCreateGroup} data-testid="inspector-create-group">
          <span aria-hidden="true">{PLUS_GLYPH}</span> {t('VIEW_BUILDER.INSPECTOR.NEW_GROUP')}
        </Button>
        <Hint>
          {groups.length === 0
            ? t('VIEW_BUILDER.INSPECTOR.FIRST_GROUP_HINT')
            : t('VIEW_BUILDER.INSPECTOR.GROUP_COUNT', { count: groups.length })}
        </Hint>
      </Group>

      {/*
        The page-level grid exists only while no group does: a grouped view's columns are each
        group's own (set in the group inspector). A rail view's content region uses it too.
      */}
      {groups.length === 0 ? (
        <Group
          title={t('VIEW_BUILDER.INSPECTOR.PAGE_COLUMNS_GROUP')}
          testId="inspector-page-columns-group"
        >
          <ColumnsPicker
            value={laneColumnsOf(body, null)}
            onChange={onSetPageColumns}
            testId="inspector-page-columns"
          />
        </Group>
      ) : null}

      <Group
        title={t('VIEW_BUILDER.INSPECTOR.SECTION_DEFAULTS_GROUP')}
        testId="inspector-section-defaults-group"
      >
        <Switch
          isSelected={pageDefaults.hideEmptyFields}
          onChange={(isSelected: boolean) =>
            onSetSectionDefault(
              'hideEmptyFields',
              isSelected === BUILT_IN.hideEmptyFields ? null : isSelected
            )
          }
          data-testid="inspector-default-hide-empty-fields"
        >
          {t('VIEW_BUILDER.INSPECTOR.DEFAULT_HIDE_EMPTY_FIELDS')}
        </Switch>
        <Switch
          isSelected={pageDefaults.hideWhenEmpty}
          onChange={(isSelected: boolean) =>
            onSetSectionDefault(
              'hideWhenEmpty',
              isSelected === BUILT_IN.hideWhenEmpty ? null : isSelected
            )
          }
          data-testid="inspector-default-hide-when-empty"
        >
          {t('VIEW_BUILDER.INSPECTOR.DEFAULT_HIDE_WHEN_EMPTY')}
        </Switch>
        <Hint testId="inspector-section-defaults-note">
          {t('VIEW_BUILDER.INSPECTOR.SECTION_DEFAULTS_HINT')}
        </Hint>
      </Group>

      <Group title={t('VIEW_BUILDER.INSPECTOR.GRAPH_GROUP')}>
        <Switch
          isSelected={graph.enabled === true}
          onChange={(isSelected: boolean) => onSetGraph({ enabled: isSelected })}
          data-testid="inspector-graph-enabled"
        >
          {t('VIEW_BUILDER.INSPECTOR.GRAPH_ENABLED')}
        </Switch>

        {graph.enabled === true ? (
          <>
            <ControlLabel>{t('VIEW_BUILDER.INSPECTOR.LAUNCH_POINTS')}</ControlLabel>
            <Switch
              isSelected={launch.headerAction === true}
              isDisabled={onlyHeaderLaunch}
              onChange={(isSelected: boolean) =>
                onSetGraph({ launchPoints: { headerAction: isSelected } })
              }
              data-testid="inspector-graph-header-action"
            >
              {t('VIEW_BUILDER.INSPECTOR.LAUNCH_HEADER')}
            </Switch>
            <Switch
              isSelected={launch.launcherSection === true}
              isDisabled={onlySectionLaunch}
              onChange={(isSelected: boolean) =>
                onSetGraph({ launchPoints: { launcherSection: isSelected } })
              }
              data-testid="inspector-graph-launcher-section"
            >
              {t('VIEW_BUILDER.INSPECTOR.LAUNCH_SECTION')}
            </Switch>
            <Hint testId="inspector-graph-launch-note">
              {onlyHeaderLaunch || onlySectionLaunch
                ? t('VIEW_BUILDER.INSPECTOR.LAUNCH_LAST')
                : t('VIEW_BUILDER.INSPECTOR.LAUNCH_REQUIRED')}
            </Hint>
            {launch.launcherSection === true && !hasLauncherSection ? (
              <Hint testId="inspector-graph-launcher-missing">
                {t('VIEW_BUILDER.INSPECTOR.LAUNCHER_SECTION_MISSING')}
              </Hint>
            ) : null}

            <p className="text-[10px] text-text-secondary" id={depthsLabelId}>
              {t('VIEW_BUILDER.INSPECTOR.ALLOWED_DEPTHS')}
            </p>
            {/*
              `ToggleButton`, not `Button` + `aria-pressed`: the primitive draws a real
              selected state (primary fill, on-primary ink) where the ghost button drew the
              pressed and unpressed states IDENTICALLY — so the allowed subset was legible
              only to a screen reader. And the row is a labelled `group`, because five
              unlabelled digits in a row do not say what they are five of.
            */}
            <div
              className="flex flex-wrap gap-1"
              role="group"
              aria-labelledby={depthsLabelId}
              data-testid="inspector-graph-depths"
            >
              {DEPTHS.map((depth) => {
                const on = allowed.includes(depth);
                return (
                  <ToggleButton
                    key={depth}
                    size="sm"
                    isSelected={on}
                    onChange={() =>
                      onSetGraph({
                        allowedDepths: on
                          ? allowed.filter((value) => value !== depth)
                          : [...allowed, depth],
                      })
                    }
                    data-testid={`inspector-graph-depth-${depth}`}
                  >
                    {String(depth)}
                  </ToggleButton>
                );
              })}
            </div>
            <SelectField
              label={t('VIEW_BUILDER.INSPECTOR.DEFAULT_DEPTH_FIELD')}
              items={(allowed.length > 0 ? [...allowed].sort((a, b) => a - b) : [...DEPTHS]).map(
                (depth) => ({ id: String(depth), label: String(depth) })
              )}
              value={graph.defaultDepth === undefined ? null : String(graph.defaultDepth)}
              onChange={(key) =>
                onSetGraph({ defaultDepth: key === null ? null : Number.parseInt(key, 10) })
              }
              testId="inspector-graph-default-depth"
            />
            <Hint testId="inspector-graph-depth-note">
              {allowed.length === 0
                ? t('VIEW_BUILDER.INSPECTOR.DEPTHS_ALL')
                : t('VIEW_BUILDER.INSPECTOR.DEPTHS_SUBSET')}
            </Hint>

            <p className="text-[10px] text-text-secondary" id={allowListLabelId}>
              {t('VIEW_BUILDER.INSPECTOR.ALLOW_LIST')}
            </p>
            {relationshipTypes === undefined ? (
              <Hint testId="inspector-graph-allow-unknown">
                {t('VIEW_BUILDER.INSPECTOR.RELATIONSHIPS_UNKNOWN')}
              </Hint>
            ) : (
              <div
                className="flex flex-wrap gap-1"
                role="group"
                aria-labelledby={allowListLabelId}
                data-testid="inspector-graph-allow-list"
              >
                {relationshipTypes.map((option) => {
                  const on = allowList.includes(option.id);
                  return (
                    <ToggleButton
                      key={option.id}
                      size="sm"
                      isSelected={on}
                      onChange={() =>
                        onSetGraph({
                          relationshipTypeAllowList: on
                            ? allowList.filter((id) => id !== option.id)
                            : [...allowList, option.id],
                        })
                      }
                      data-testid={`inspector-graph-allow-${option.id}`}
                    >
                      {option.displayName || option.id}
                    </ToggleButton>
                  );
                })}
              </div>
            )}
            <Hint testId="inspector-graph-allow-note">
              {allowList.length === 0
                ? t('VIEW_BUILDER.INSPECTOR.ALLOW_LIST_ALL')
                : t('VIEW_BUILDER.INSPECTOR.ALLOW_LIST_SUBSET', { count: allowList.length })}
            </Hint>
          </>
        ) : (
          <Hint testId="inspector-graph-off-note">{t('VIEW_BUILDER.INSPECTOR.GRAPH_OFF')}</Hint>
        )}
      </Group>
    </>
  );
}

/** Decorative, never copy. */
const PLUS_GLYPH = '\uFF0B';
