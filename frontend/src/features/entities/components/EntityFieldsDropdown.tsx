/**
 * `EntityFieldsDropdown` — which summary rows an entity card shows, PER TYPE.
 *
 * ## Why this is not `FieldsDropdown`
 *
 * The asset version edits one global ordered list drawn from `FIELD_REGISTRY`, because every
 * asset has the same fields. An entity card's rows are the type's AUTHORED `listColumns`, so
 * "which fields?" has a different answer for every type and no fixed registry to enumerate:
 * a tenant type created this afternoon has columns nobody hardcoded. The control therefore
 * has to be keyed on the type, which is exactly the shape
 * `cardPreferencesStore.entityFields.visibleFieldsByType` already has.
 *
 * That slice predates this component and was orphaned — its only reader was the retired
 * `families/EntityCard`. Wiring it here rather than adding a parallel one keeps a single
 * persisted, migrated home for the preference.
 *
 * ## The one rule that matters
 *
 * **Absent means "no preference", not "nothing visible".** A type with no stored list shows
 * the author's default (the first `MAX_SUMMARY_COLUMNS`), so a user who has never opened this
 * dropdown sees a sensible card. Because of that, every write here sends the FULL explicit
 * list — `setEntityVisibleFields`, never `toggleEntityField`, whose first call on an absent
 * type would produce a one-element list and read as "hide everything else". Reset deletes the
 * key and returns to the default.
 *
 * Only types actually ON SCREEN get a section. The catalog can be long, most of it irrelevant
 * to the current filter, and a control that lists types the user is not looking at buries the
 * ones they are.
 */

import { SlidersHorizontal } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Checkbox, Popover } from '@/shared/components/ui/primitives';
import { DynamicIcon } from '@/shared/utils/iconMap';
import {
  useEntityFieldPreferences,
  useCardPreferencesActions,
} from '@/stores/cardPreferencesStore';
import { MAX_SUMMARY_COLUMNS, entityCardColumnPaths } from '../model/entityCard';
import { humanizeFieldName } from './entity-metadata-model';
import type { EntityIdentity } from '../view-renderer/identity';

/** One type's editable rows: its identity (for the label + icon) and its column paths. */
export interface EntityFieldsGroup {
  typeId: string;
  identity: EntityIdentity;
}

export interface EntityFieldsDropdownProps {
  /**
   * The types present in the current result set, in display order. Empty → the trigger is
   * still rendered (so the toolbar does not reflow as the grid loads) with an empty-state
   * line inside.
   */
  groups: EntityFieldsGroup[];
  className?: string;
}

/** The label for one column path — the card's own humanizer, so the two always agree. */
function columnLabel(path: string): string {
  return humanizeFieldName(path.includes('.') ? (path.split('.').pop() ?? path) : path);
}

export function EntityFieldsDropdown({ groups, className }: EntityFieldsDropdownProps) {
  const { t } = useI18n(['entities', 'common']);
  const { visibleFieldsByType } = useEntityFieldPreferences();
  const { setEntityVisibleFields, resetEntityFields } = useCardPreferencesActions();

  const editable = groups
    .map((group) => ({ ...group, paths: entityCardColumnPaths(group.identity.presentation) }))
    .filter((group) => group.paths.length > 0);

  return (
    <Popover
      placement="bottom end"
      className={className}
      trigger={
        <Button
          variant="ghost"
          size="sm"
          aria-label={t('common:LABELS.METADATA_FIELDS')}
          data-testid="entity-fields-dropdown-trigger"
        >
          <SlidersHorizontal className="h-4 w-4" />
          <span className="hidden sm:inline">{t('common:LABELS.FIELDS')}</span>
        </Button>
      }
    >
      <div
        className="flex max-h-96 w-64 flex-col gap-2 overflow-y-auto p-2"
        data-testid="entity-fields-dropdown-panel"
      >
        {editable.length === 0 ? (
          <p className="px-1 py-2 text-sm text-text-secondary">
            {t('entities:CARD.NO_FIELDS_TO_CONFIGURE')}
          </p>
        ) : (
          editable.map(({ typeId, identity, paths }) => {
            /*
              With no stored preference the card shows the author's DEFAULT — the first
              `MAX_SUMMARY_COLUMNS` paths — so that, not "everything", is what the boxes must
              reflect. Rendering all of them checked was wrong twice over: it claimed rows the
              card was not showing, and because `isVisible` also feeds the write, unchecking
              one row wrote every OTHER path as an explicit selection. On a type with five
              authored columns, unchecking the first row made the fourth and fifth APPEAR — the
              user removed a row and gained two. It went unnoticed because both the seeded
              `person` type and the dropdown's own fixture author exactly three.
            */
            const stored = visibleFieldsByType[typeId] ?? null;
            const shownByDefault = paths.slice(0, MAX_SUMMARY_COLUMNS);
            const isVisible = (path: string) =>
              stored === null ? shownByDefault.includes(path) : stored.includes(path);

            return (
              <section key={typeId} className="flex flex-col gap-0.5" data-field-group={typeId}>
                <div className="flex items-center justify-between gap-2 px-1">
                  <span className="flex min-w-0 items-center gap-1.5 text-xs font-medium uppercase tracking-wide text-text-secondary">
                    <DynamicIcon icon={identity.icon} className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">{identity.label}</span>
                  </span>
                  {stored !== null && (
                    <Button
                      variant="ghost"
                      size="sm"
                      className="!h-6 !px-1.5 text-xs"
                      onPress={() => resetEntityFields(typeId)}
                      data-testid={`entity-fields-reset-${typeId}`}
                    >
                      {t('common:ACTIONS.RESET')}
                    </Button>
                  )}
                </div>
                <ul className="flex flex-col gap-0.5">
                  {paths.map((path) => (
                    <li key={path} className="flex items-center gap-2 rounded-lg px-1 py-1">
                      <Checkbox
                        isSelected={isVisible(path)}
                        // Always writes the WHOLE list — see the module doc on why
                        // `toggleEntityField` is wrong for an absent preference.
                        onChange={(checked) =>
                          setEntityVisibleFields(
                            typeId,
                            checked
                              ? paths.filter((p) => p === path || isVisible(p))
                              : paths.filter((p) => p !== path && isVisible(p))
                          )
                        }
                        aria-label={columnLabel(path)}
                        data-testid={`entity-field-${typeId}-${path}`}
                      >
                        <span className="truncate text-sm text-text">{columnLabel(path)}</span>
                      </Checkbox>
                    </li>
                  ))}
                </ul>
              </section>
            );
          })
        )}
      </div>
    </Popover>
  );
}
