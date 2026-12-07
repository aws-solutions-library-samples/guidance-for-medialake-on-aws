/**
 * AppearanceDropdown — Page-independent configuration component for controlling
 * card display appearance: size, aspect ratio, thumbnail scale, and metadata visibility.
 *
 * Reads/writes from cardPreferencesStore.
 * Uses compound Dropdown API with icon-grid controls and switch toggles
 * for a polished, visual settings popover.
 *
 * Requirements: 10.5, 10.6, 10.7
 */

import { useI18n } from '@/i18n';
import { Button, Header } from '@/shared/components/ui/primitives';
import { Dropdown } from '@/config/design-system';
import {
  useCardSize,
  useAspectRatio,
  useThumbnailScale,
  useShowMetadata,
  useHideEmptyMetadataFields,
  useViewMode,
  useGroupBy,
  useCardPreferencesActions,
  type CardSize,
  type AspectRatio,
  type ThumbnailScale,
  type ViewMode,
} from '@/stores/cardPreferencesStore';
import {
  SlidersHorizontal,
  ChevronDown,
  Layers,
  LayoutGrid,
  Minimize,
  Maximize,
  Grid3x3,
  List,
  Table2,
  Eye,
  EyeOff,
  ListFilter,
  Group,
  Ungroup,
} from 'lucide-react';
import { clsx } from 'clsx';
import { memo, useCallback, useState } from 'react';

// Types

export interface AppearanceDropdownProps {
  className?: string;
  /**
   * Show the view-mode row (grid / list / table).
   *
   * Off for surfaces that have exactly one layout. The blended search results are
   * the case this exists for: both kinds of card render in one grid, so offering
   * "list" or "table" there would advertise layouts the surface cannot produce —
   * but card SIZE, aspect ratio, thumbnail scale and the metadata toggle all apply
   * to it, and hiding this whole control to suppress one row took those away too.
   *
   * @default true
   */
  showViewModes?: boolean;
  /**
   * Show the "Group by Type" toggle beside "Show Metadata".
   *
   * Opt-IN (the reverse default of `showViewModes`), because only surfaces whose
   * grid actually implements grouped sections may advertise it — the entities
   * page is the one that does. The preference itself lives in the shared store
   * (`groupBy: 'none' | 'type'`) like every other appearance setting.
   *
   * @default false
   */
  showGroupByType?: boolean;
  /**
   * Show the entity-only "Hide Empty Fields" toggle. The preference is shared
   * with entity search cards, but only entity-capable surfaces advertise it.
   *
   * @default false
   */
  showHideEmptyMetadataFields?: boolean;
}

// IconButton — pill-style selection button with icon + label

interface IconButtonProps {
  isSelected: boolean;
  onClick: () => void;
  icon: React.ComponentType<{ className?: string }>;
  label?: string;
  'aria-label': string;
  /** Tighter padding + smaller icon/label (view-mode row). */
  dense?: boolean;
  /** Standalone on/off control rather than one option among several — adds `aria-pressed`. */
  isToggle?: boolean;
}

const IconButton = memo(function IconButton({
  isSelected,
  onClick,
  icon: Icon,
  label,
  'aria-label': ariaLabel,
  dense,
  isToggle,
}: IconButtonProps) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={ariaLabel}
      // A radio-style choice (size, ratio, scale) is described by which one is selected, so
      // it needs no pressed state. A standalone TOGGLE has to announce its own.
      aria-pressed={isToggle ? isSelected : undefined}
      className={clsx(
        'flex w-full min-w-0 flex-col items-center justify-center gap-1 rounded-lg border-2',
        dense ? 'p-1.5' : 'p-2',
        // Only paint/transform transitions — animating layout properties
        // (width/padding) feeds the popover's ResizeObserver a moving
        // target and causes a reposition feedback loop.
        'transition-[border-color,background-color,color,transform] duration-200',
        'hover:scale-105 active:scale-95',
        isSelected
          ? 'border-[var(--color-primary)] bg-[var(--color-primary)]/10'
          : 'border-[var(--surface-border)] hover:border-[var(--color-text-secondary)]'
      )}
    >
      <Icon
        className={clsx(
          dense ? 'h-4 w-4' : 'h-5 w-5',
          'shrink-0',
          isSelected ? 'text-[var(--color-primary)]' : 'text-[var(--color-text-secondary)]'
        )}
      />
      {label && (
        <span
          className={clsx(
            'text-center leading-tight font-medium',
            dense ? 'text-[9px]' : 'text-[10px]',
            isSelected ? 'text-[var(--color-primary)]' : 'text-[var(--color-text-secondary)]'
          )}
        >
          {label}
        </span>
      )}
    </button>
  );
});

// AspectRatioIcon — custom shape icon for aspect ratio buttons

/**
 * Outline-box icon. Color flows via `border-current` from the className
 * IconButton passes (module-level wrappers below keep component identity
 * STABLE across renders — inline `() => <AspectRatioIcon/>` closures would
 * remount the subtree every render).
 */
function AspectRatioIcon({
  widthClass,
  heightClass,
  className,
}: {
  widthClass: string;
  heightClass: string;
  className?: string;
}) {
  return (
    <div className={clsx('flex items-center justify-center', className)}>
      <div className={clsx(widthClass, heightClass, 'rounded border-2 border-current')} />
    </div>
  );
}

const PortraitRatioIcon = ({ className }: { className?: string }) => (
  <AspectRatioIcon widthClass="w-3" heightClass="h-5" className={className} />
);
const SquareRatioIcon = ({ className }: { className?: string }) => (
  <AspectRatioIcon widthClass="w-4" heightClass="h-4" className={className} />
);
const LandscapeRatioIcon = ({ className }: { className?: string }) => (
  <AspectRatioIcon widthClass="w-5" heightClass="h-3" className={className} />
);

// View mode config

const VIEW_MODES: {
  mode: ViewMode;
  icon: React.ComponentType<{ className?: string }>;
  labelKey: string;
}[] = [
  { mode: 'grid', icon: LayoutGrid, labelKey: 'VIEW_MODE.GRID' },
  { mode: 'grid-compact', icon: Grid3x3, labelKey: 'VIEW_MODE.GRID_COMPACT' },
  { mode: 'list', icon: List, labelKey: 'VIEW_MODE.LIST' },
  { mode: 'table', icon: Table2, labelKey: 'VIEW_MODE.TABLE' },
];

// AppearanceDropdown

export const AppearanceDropdown = memo(function AppearanceDropdown({
  className,
  showViewModes = true,
  showGroupByType = false,
  showHideEmptyMetadataFields = false,
}: AppearanceDropdownProps) {
  const { t } = useI18n('common');
  const cardSize = useCardSize();
  const aspectRatio = useAspectRatio();
  const thumbnailScale = useThumbnailScale();
  const showMetadata = useShowMetadata();
  const hideEmptyMetadataFields = useHideEmptyMetadataFields();
  const viewMode = useViewMode();
  const groupBy = useGroupBy();
  const {
    setCardSize,
    setAspectRatio,
    setThumbnailScale,
    toggleMetadata,
    toggleHideEmptyMetadataFields,
    setViewMode,
    setGroupBy,
  } = useCardPreferencesActions();

  const [isOpen, setIsOpen] = useState(false);

  // Memoize callbacks to prevent unnecessary re-renders
  const handleCardSizeChange = useCallback((size: CardSize) => setCardSize(size), [setCardSize]);
  const handleViewModeChange = useCallback((mode: ViewMode) => setViewMode(mode), [setViewMode]);
  const handleAspectRatioChange = useCallback(
    (ratio: AspectRatio) => setAspectRatio(ratio),
    [setAspectRatio]
  );
  const handleThumbnailScaleChange = useCallback(
    (scale: ThumbnailScale) => setThumbnailScale(scale),
    [setThumbnailScale]
  );
  const handleMetadataToggle = useCallback(() => toggleMetadata(), [toggleMetadata]);
  const handleHideEmptyMetadataToggle = useCallback(
    () => toggleHideEmptyMetadataFields(),
    [toggleHideEmptyMetadataFields]
  );
  const isGroupedByType = groupBy === 'type';
  const handleGroupByTypeToggle = useCallback(
    () => setGroupBy(isGroupedByType ? 'none' : 'type'),
    [setGroupBy, isGroupedByType]
  );

  return (
    <Dropdown isOpen={isOpen} onOpenChange={setIsOpen}>
      <Button
        variant="ghost"
        size="sm"
        className={clsx('gap-2', className)}
        aria-label={t('LABELS.APPEARANCE')}
        data-testid="appearance-dropdown-trigger"
      >
        <SlidersHorizontal className="w-4 h-4" />
        <span className="hidden sm:inline text-sm font-medium">{t('LABELS.APPEARANCE')}</span>
        <ChevronDown className="w-3.5 h-3.5" />
      </Button>

      <Dropdown.Popover
        placement="bottom end"
        className={clsx(showHideEmptyMetadataFields ? 'w-72' : 'w-64', 'p-2')}
      >
        <Dropdown.Menu aria-label={t('LABELS.APPEARANCE')} selectionMode="none">
          {/* View Mode Section — omitted entirely on single-layout surfaces rather
              than rendered hidden, so it is not in the menu's focus order. */}
          {showViewModes && (
            <Dropdown.Section>
              <Header>{t('LABELS.VIEW_MODE')}</Header>
              <Dropdown.Item
                id="view-mode"
                className="!p-0 !opacity-100 !cursor-default hover:!bg-transparent"
                textValue={t('LABELS.VIEW_MODE')}
              >
                <div
                  className="grid w-full grid-cols-4 gap-1.5 p-1"
                  data-testid="appearance-view-mode"
                >
                  {VIEW_MODES.map(({ mode, icon, labelKey }) => (
                    <IconButton
                      key={mode}
                      dense
                      isSelected={viewMode === mode}
                      onClick={() => handleViewModeChange(mode)}
                      icon={icon}
                      label={t(labelKey)}
                      aria-label={t(labelKey)}
                    />
                  ))}
                </div>
              </Dropdown.Item>
            </Dropdown.Section>
          )}

          {/* Card Size Section */}
          <Dropdown.Section>
            <Header>{t('LABELS.CARD_SIZE')}</Header>
            <Dropdown.Item
              id="card-size"
              className="!p-0 !opacity-100 !cursor-default hover:!bg-transparent"
              textValue={t('LABELS.CARD_SIZE')}
            >
              <div className="grid w-full grid-cols-3 gap-2 p-1">
                <IconButton
                  isSelected={cardSize === 'small'}
                  onClick={() => handleCardSizeChange('small')}
                  icon={Layers}
                  label={t('LABELS.SMALL')}
                  aria-label={t('LABELS.SMALL')}
                />
                <IconButton
                  isSelected={cardSize === 'medium'}
                  onClick={() => handleCardSizeChange('medium')}
                  icon={Layers}
                  label={t('LABELS.MEDIUM')}
                  aria-label={t('LABELS.MEDIUM')}
                />
                <IconButton
                  isSelected={cardSize === 'large'}
                  onClick={() => handleCardSizeChange('large')}
                  icon={LayoutGrid}
                  label={t('LABELS.LARGE')}
                  aria-label={t('LABELS.LARGE')}
                />
              </div>
            </Dropdown.Item>
          </Dropdown.Section>

          {/* Aspect Ratio Section */}
          <Dropdown.Section>
            <Header>{t('LABELS.ASPECT_RATIO')}</Header>
            <Dropdown.Item
              id="aspect-ratio"
              className="!p-0 !opacity-100 !cursor-default hover:!bg-transparent"
              textValue={t('LABELS.ASPECT_RATIO')}
            >
              <div className="grid w-full grid-cols-3 gap-2 p-1">
                <IconButton
                  isSelected={aspectRatio === 'portrait'}
                  onClick={() => handleAspectRatioChange('portrait')}
                  icon={PortraitRatioIcon}
                  label={t('LABELS.PORTRAIT')}
                  aria-label={t('LABELS.PORTRAIT')}
                />
                <IconButton
                  isSelected={aspectRatio === 'square'}
                  onClick={() => handleAspectRatioChange('square')}
                  icon={SquareRatioIcon}
                  label={t('LABELS.SQUARE')}
                  aria-label={t('LABELS.SQUARE')}
                />
                <IconButton
                  isSelected={aspectRatio === 'landscape'}
                  onClick={() => handleAspectRatioChange('landscape')}
                  icon={LandscapeRatioIcon}
                  label={t('LABELS.LANDSCAPE')}
                  aria-label={t('LABELS.LANDSCAPE')}
                />
              </div>
            </Dropdown.Item>
          </Dropdown.Section>

          {/* Thumbnail Scale Section */}
          <Dropdown.Section>
            <Header>{t('LABELS.THUMBNAIL_SCALE')}</Header>
            <Dropdown.Item
              id="thumbnail-scale"
              className="!p-0 !opacity-100 !cursor-default hover:!bg-transparent"
              textValue={t('LABELS.THUMBNAIL_SCALE')}
            >
              <div className="grid w-full grid-cols-2 gap-2 p-1">
                <IconButton
                  isSelected={thumbnailScale === 'fit'}
                  onClick={() => handleThumbnailScaleChange('fit')}
                  icon={Minimize}
                  label={t('LABELS.FIT')}
                  aria-label={t('LABELS.FIT')}
                />
                <IconButton
                  isSelected={thumbnailScale === 'fill'}
                  onClick={() => handleThumbnailScaleChange('fill')}
                  icon={Maximize}
                  label={t('LABELS.FILL')}
                  aria-label={t('LABELS.FILL')}
                />
              </div>
            </Dropdown.Item>
          </Dropdown.Section>

          {/* Options Section */}
          <Dropdown.Section>
            <Header>{t('LABELS.OPTIONS')}</Header>
            <Dropdown.Item
              id="options"
              className="!p-0 !opacity-100 !cursor-default hover:!bg-transparent"
              textValue={t('LABELS.SHOW_METADATA')}
            >
              {/*
                A BUTTON, not a `Switch`, and that is a bug fix rather than a style choice.
                A RAC `Switch` nested in a `MenuItem` never receives a real mouse press — the
                item's own `usePress` wins the pointerdown, so the switch's press never
                completes. Measured on the deployed app: `el.click()` and keyboard Space both
                toggled the store, while an actual click did nothing, on `/assets` as well as
                here. Every other row in this dropdown is a native `<button onClick>` and
                every one of them works, so this row now uses the same mechanism.

                Moving the switch out from under the item is not available: the compound Menu
                API extracts only `Menu.Menu` content from inside `Menu.Popover` and discards
                any sibling.
              */}
              <div
                className={clsx(
                  'grid w-full gap-2 p-1',
                  showGroupByType && showHideEmptyMetadataFields
                    ? 'grid-cols-3'
                    : showGroupByType || showHideEmptyMetadataFields
                      ? 'grid-cols-2'
                      : 'grid-cols-1'
                )}
              >
                <IconButton
                  isToggle
                  isSelected={showMetadata}
                  onClick={handleMetadataToggle}
                  icon={showMetadata ? Eye : EyeOff}
                  label={t('LABELS.SHOW_METADATA')}
                  aria-label={t('LABELS.SHOW_METADATA')}
                />
                {showHideEmptyMetadataFields && (
                  <IconButton
                    isToggle
                    isSelected={hideEmptyMetadataFields}
                    onClick={handleHideEmptyMetadataToggle}
                    icon={ListFilter}
                    label={t('LABELS.HIDE_EMPTY_FIELDS')}
                    aria-label={t('LABELS.HIDE_EMPTY_FIELDS')}
                  />
                )}
                {/* Same mechanism as Show Metadata (native button — see the note
                    above), and opt-in per surface: only a grid that implements
                    grouped sections may advertise the control. */}
                {showGroupByType && (
                  <IconButton
                    isToggle
                    isSelected={isGroupedByType}
                    onClick={handleGroupByTypeToggle}
                    icon={isGroupedByType ? Group : Ungroup}
                    label={t('LABELS.GROUP_BY_TYPE')}
                    aria-label={t('LABELS.GROUP_BY_TYPE')}
                  />
                )}
              </div>
            </Dropdown.Item>
          </Dropdown.Section>
        </Dropdown.Menu>
      </Dropdown.Popover>
    </Dropdown>
  );
});
