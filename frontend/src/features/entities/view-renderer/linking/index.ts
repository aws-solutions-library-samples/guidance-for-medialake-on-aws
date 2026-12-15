/**
 * Section linking: the page-scoped link bus and the pure
 * row model the linked sections share (periods, brush, categories).
 */

export {
  LinkBusProvider,
  useHasPanTarget,
  useLinkBusActions,
  useLinkedBrush,
  useLinkedHover,
  useLinkedPan,
  useLinkedPinBadge,
  usePublishPinBadges,
  useRegisterPanTarget,
  useSectionLink,
} from './LinkBusContext';
export type { SectionLink } from './LinkBusContext';
export { agreedPinBadge, isLinkingEnabled, linkKeyOf, sectionLinkKey } from './linkBus';
export type { LinkBusActions, LinkPan, PinBadge, PinBadges } from './linkBus';
export {
  CATEGORY_BAR_CLASS,
  CATEGORY_BORDER_CLASS,
  CATEGORY_MAX_DISTINCT,
  CATEGORY_RING_CLASS,
  CATEGORY_SLOT_COUNT,
  CATEGORY_SWATCH_CLASS,
  EDGE_END_FIELD,
  EDGE_START_FIELD,
  KNOWN_EDGE_VOCABULARIES,
  PIN_FACE_CLASS,
  brushOfPeriod,
  categoryFieldOf,
  categoryLegendOf,
  categorySlotOf,
  edgeCategoryOf,
  edgePeriodOf,
  edgeValueLabel,
  edgeValueLabelKey,
  isDated,
  isOutsideBrush,
  periodOutsideBrush,
} from './linkedRows';
export type {
  CategoryLegend,
  CategoryLegendEntry,
  CategorySlot,
  EdgePeriod,
  LinkBrush,
} from './linkedRows';
