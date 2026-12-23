/**
 * What each connector type's detail page shows beyond the generic one.
 *
 * The detail page is generic: tabs and actions follow the capabilities the connector's
 * version declares. A type that has its own page names it here, and only here: its
 * overview section and the wording of its Sources tab. A type that is not listed
 * (S3, TAMS and every type to come) keeps the generic page unchanged.
 */

import type { Connector } from '../types';

/** The overview a type shows under its health band. `default` is the generic one. */
export type OverviewKind = 'default' | 'box';

/** The wording set of the Sources tab. `default` is the live-source wording. */
export type SourcesWording = 'default' | 'box';

export interface ConnectorTypePage {
  overview: OverviewKind;
  sources: SourcesWording;
}

const GENERIC: ConnectorTypePage = {
  overview: 'default',
  sources: 'default',
};

const TYPE_PAGES: Readonly<Record<string, ConnectorTypePage>> = {
  box: { overview: 'box', sources: 'box' },
};

/** What the delete dialog reads to choose its note about the source system. */
export type DeleteNoteSubject = Pick<
  Partial<Connector>,
  'sourceStorage' | 'landingBucket' | 'declaration'
>;

/**
 * Whether the connector copies out of a source storage into a landing bucket. Read from
 * what the API serves for the connector (its `sourceStorage`, and its `landingBucket` or a
 * declared `setup`), never from its type name.
 */
export function copiesIntoLandingBucket(subject: DeleteNoteSubject): boolean {
  return !!subject.sourceStorage && (!!subject.landingBucket || !!subject.declaration?.setup);
}

/**
 * The message key (`settings`) of the delete dialog's note about the source system.
 * A connector with a source storage and a landing bucket (or a setup) says that the files
 * in the source system are never changed and that the copies and the landing bucket stay.
 * When its declaration is not known, or declares a setup, it adds that the deployment in
 * the customer's own cloud is removed there by the customer. A connector without a source
 * storage and a landing bucket keeps the S3 note.
 */
export function deleteSourceNoteKey(subject: DeleteNoteSubject): string {
  if (!copiesIntoLandingBucket(subject)) return 'CONNECTORS.DELETE_DIALOG.SOURCE_SAFE';
  const hasNoDeployment = !!subject.declaration && !subject.declaration.setup;
  return hasNoDeployment
    ? 'CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING_KEPT'
    : 'CONNECTORS.DELETE_DIALOG.SOURCE_SAFE_LANDING';
}

/** The page of a connector type; the generic page for a type with none. */
export function connectorTypePage(connectorType: string | null | undefined): ConnectorTypePage {
  return (connectorType ? TYPE_PAGES[connectorType] : undefined) ?? GENERIC;
}

/** The message keys (`settings` namespace) of the Sources tab's own wording. */
export interface SourcesKeys {
  tab: string;
  title: string;
  desc: string;
  add: string;
  addTitle: string;
  addDesc: string;
  searchLabel: string;
  searchPlaceholder: string;
  empty: string;
  loadFailed: string;
  colSource: string;
  removeTitle: string;
  removeDesc: string;
  removeConfirm: string;
  removeAria: string;
  /** The live-source columns: Latest media, Lag, Derived assets, Analysed. */
  liveColumns: boolean;
  /** The detail page's quick stat: sources live / failing. */
  quickStat: string;
  /** The quick stat's first number: the sources that are live, or all that are watched (a Box folder is never live). */
  quickStatCount: 'live' | 'watched';
  /** The settings dialog of a watched source. */
  settingsDesc: string;
  /** The settings step of the Add dialog, before a source is watched. */
  settingsBeforeWatchDesc: string;
}

const GENERIC_SOURCES: SourcesKeys = {
  tab: 'CONNECTORS.DETAIL.TAB_SOURCES',
  title: 'CONNECTORS.SOURCES.TITLE',
  desc: 'CONNECTORS.SOURCES.DESC',
  add: 'CONNECTORS.SOURCES.ADD',
  addTitle: 'CONNECTORS.SOURCES.ADD_TITLE',
  addDesc: 'CONNECTORS.SOURCES.ADD_DESC',
  searchLabel: 'CONNECTORS.SOURCES.SEARCH_LABEL',
  searchPlaceholder: 'CONNECTORS.SOURCES.SEARCH_PLACEHOLDER',
  empty: 'CONNECTORS.SOURCES.EMPTY',
  loadFailed: 'CONNECTORS.SOURCES.LOAD_FAILED',
  colSource: 'CONNECTORS.SOURCES.COL_SOURCE',
  removeTitle: 'CONNECTORS.SOURCES.REMOVE_TITLE',
  removeDesc: 'CONNECTORS.SOURCES.REMOVE_DESC',
  removeConfirm: 'CONNECTORS.SOURCES.REMOVE_CONFIRM',
  removeAria: 'CONNECTORS.SOURCES.REMOVE_ARIA',
  liveColumns: true,
  quickStat: 'CONNECTORS.DETAIL.SOURCES_LIVE_FAILING',
  quickStatCount: 'live',
  settingsDesc: 'CONNECTORS.SOURCES.SETTINGS_DESC',
  settingsBeforeWatchDesc: 'CONNECTORS.SOURCES.SETTINGS_BEFORE_WATCH_DESC',
};

const BOX_SOURCES: SourcesKeys = {
  tab: 'CONNECTORS.BOX.SOURCES.TAB',
  title: 'CONNECTORS.BOX.SOURCES.TITLE',
  desc: 'CONNECTORS.BOX.SOURCES.DESC',
  add: 'CONNECTORS.BOX.SOURCES.ADD',
  addTitle: 'CONNECTORS.BOX.SOURCES.ADD_TITLE',
  addDesc: 'CONNECTORS.BOX.SOURCES.ADD_DESC',
  searchLabel: 'CONNECTORS.BOX.SOURCES.SEARCH_LABEL',
  searchPlaceholder: 'CONNECTORS.BOX.SOURCES.SEARCH_PLACEHOLDER',
  empty: 'CONNECTORS.BOX.SOURCES.EMPTY',
  loadFailed: 'CONNECTORS.BOX.SOURCES.LOAD_FAILED',
  colSource: 'CONNECTORS.BOX.SOURCES.COL_FOLDER',
  removeTitle: 'CONNECTORS.BOX.SOURCES.REMOVE_TITLE',
  removeDesc: 'CONNECTORS.BOX.SOURCES.REMOVE_DESC',
  removeConfirm: 'CONNECTORS.BOX.SOURCES.REMOVE_CONFIRM',
  removeAria: 'CONNECTORS.BOX.SOURCES.REMOVE_ARIA',
  liveColumns: false,
  quickStat: 'CONNECTORS.BOX.SOURCES.QUICK_STAT',
  quickStatCount: 'watched',
  settingsDesc: 'CONNECTORS.BOX.SOURCES.SETTINGS_DESC',
  settingsBeforeWatchDesc: 'CONNECTORS.BOX.SOURCES.SETTINGS_BEFORE_WATCH_DESC',
};

/** How a type's webhook is worded and what can be done to it. */
export interface WebhookWords {
  /** The message key (`settings`) of the panel's title. */
  title: string;
  /**
   * Whether the panel offers "Rotate key". A Box webhook is signed with the keys of its
   * integration, which are rotated there. A connector whose version declares a `setup` has
   * no key the store webhook can rotate: its sender is proven by a signed token, or its key
   * is made on the setup panel ("Make a new key").
   */
  rotatable: boolean;
}

const GENERIC_WEBHOOK: WebhookWords = { title: 'CONNECTORS.WEBHOOK.TITLE', rotatable: true };
const SETUP_WEBHOOK: WebhookWords = { title: 'CONNECTORS.WEBHOOK.TITLE', rotatable: false };
const BOX_WEBHOOK: WebhookWords = { title: 'CONNECTORS.BOX.WEBHOOK.TITLE', rotatable: false };

/**
 * The webhook panel's wording for a connector (the store webhook for every type but Box).
 * Whether the key can be rotated here is read from the connector's declaration, never from
 * its type name.
 */
export function webhookWords(
  connectorType: string | null | undefined,
  declaration?: { setup?: unknown } | null
): WebhookWords {
  if (connectorTypePage(connectorType).overview === 'box') return BOX_WEBHOOK;
  return declaration?.setup ? SETUP_WEBHOOK : GENERIC_WEBHOOK;
}

/** The Sources tab's wording for a type's page. */
export function sourcesKeys(connectorType: string | null | undefined): SourcesKeys {
  return connectorTypePage(connectorType).sources === 'box' ? BOX_SOURCES : GENERIC_SOURCES;
}
