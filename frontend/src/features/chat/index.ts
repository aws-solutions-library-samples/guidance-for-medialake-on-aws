/**
 * Chat Feature - Public Exports
 *
 * AI Assistant chat interface with session management and
 * integration with AWS AgentCore Runtime.
 */

// Types
export type { ChatMessage, ChatSession, ChatState, ChatActions } from './types';

// Store (atomic selectors)
export {
  useChatIsOpen,
  useChatSessions,
  useActiveSessionId,
  useChatMessages,
  useChatIsLoading,
  useChatInputValue,
  useChatError,
  useActiveSession,
  useChatActions,
} from './store';

// Components
export { ChatPanel } from './components';

// Mention subsystem — pure grammar/contract + hooks reused later
export type { ResolvedReference, MentionToken, CapabilitiesDocument } from './mentions/types';
export {
  parseMention,
  serializeMention,
  validateParts,
  scanMentions,
  useMentionCapabilities,
} from './mentions';
