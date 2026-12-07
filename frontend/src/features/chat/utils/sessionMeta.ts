/**
 * Helpers for the session-list row metadata (title + last-message preview).
 *
 * Shared because two paths derive them: the live AG-UI message stream (see
 * ChatRunNotifier) and the server history load for a session being opened (see
 * chatStore.loadSessionMessages).
 */

/**
 * AG-UI message content is either a plain string or an array of typed parts.
 * Pull out the readable text so it can be used for a row preview or a title.
 */
export function messageText(content: unknown): string {
  if (typeof content === 'string') return content.trim();
  if (Array.isArray(content)) {
    return content
      .map((part) =>
        part && typeof part === 'object' && typeof (part as { text?: unknown }).text === 'string'
          ? (part as { text: string }).text
          : ''
      )
      .join(' ')
      .trim();
  }
  return '';
}

/**
 * Flatten markdown into readable single-line text for a list row. Agent replies
 * routinely contain bold, headings, tables, links and code fences, which look
 * like noise ("You have **10 pipelines** ... | # | Name |") in a one-line
 * preview.
 */
export function plainText(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, ' ') // fenced code blocks
    .replace(/`([^`]*)`/g, '$1') // inline code
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ') // images
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1') // links → label
    .replace(/^\s{0,3}#{1,6}\s+/gm, '') // headings
    .replace(/^\s{0,3}>\s?/gm, '') // block quotes
    .replace(/^\s*[-*+]\s+/gm, '') // list bullets
    .replace(/^\s*\|?[-:\s|]+\|\s*$/gm, ' ') // table separator rows
    .replace(/\|/g, ' ') // remaining table pipes
    .replace(/(\*\*|__)(.*?)\1/g, '$2') // bold
    .replace(/(\*|_)(.*?)\1/g, '$2') // italics
    .replace(/~~(.*?)~~/g, '$1') // strikethrough
    .replace(/\s+/g, ' ')
    .trim();
}

/** Single-line preview text for a session row. */
export function derivePreview(text: string): string {
  return plainText(text).slice(0, 100);
}

/** A short, single-line session title derived from the first user message. */
export function deriveTitle(text: string): string {
  const oneLine = plainText(text);
  if (!oneLine) return '';
  return oneLine.length > 60 ? `${oneLine.slice(0, 57)}…` : oneLine;
}
