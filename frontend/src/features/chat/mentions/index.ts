/**
 * Chat mention subsystem — contract-driven mention composer plumbing.
 *
 * Pure grammar/contract modules (parse/serialize/validate + document
 * accessors) are React-free and reused by tests; the hooks own the
 * capabilities data plane and live resolution.
 */

export * from './types';
export {
  MENTION_SIGIL,
  readMentionAt,
  parseMention,
  scanMentions,
  serializeMention,
  effectiveKey,
  validateParts,
  detectActiveMention,
  type RawMention,
  type ActiveMention,
} from './grammar';
export {
  isDormant,
  getTypeEntry,
  getTypeSuggestions,
  getKeySuggestions,
  getDefaultKeyPolicy,
  isKeySearchable,
  buildResolverPath,
  type MentionGroup,
  type TypeSuggestion,
  type KeySuggestion,
} from './contract';
export {
  useMentionCapabilities,
  mentionCapabilitiesKey,
  MENTION_CAPABILITIES_STALE_MS,
} from './useMentionCapabilities';
export {
  useMentionResolver,
  resolveMention,
  toSuggestions,
  RESOLVER_DEBOUNCE_MS,
  type UseMentionResolverArgs,
  type UseMentionResolverResult,
} from './useMentionResolver';
