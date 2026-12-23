/**
 * The conversation as Markdown, for "Copy as markdown": the title, then each speaker's text.
 * Tool calls, reasoning and generated media are left out; only text parts are kept. Messages of
 * one speaker in a row (an agent turn is several messages) share one heading.
 */

interface MessageLike {
  role?: string;
  content?: readonly { type?: string; text?: string }[];
}

export function threadToMarkdown(
  title: string,
  messages: readonly MessageLike[],
  names: { you: string; agent: string }
): string {
  // One heading line: a title with new lines must not be able to start another block.
  const blocks: string[] = [`# ${title.replace(/\s+/g, ' ').trim()}`];
  let speaker: string | null = null;
  for (const message of messages) {
    if (message.role !== 'user' && message.role !== 'assistant') continue;
    if (!Array.isArray(message.content)) continue;
    const text = message.content
      .filter((part) => part.type === 'text' && typeof part.text === 'string')
      .map((part) => (part.text as string).trim())
      .filter(Boolean)
      .join('\n\n');
    if (!text) continue;
    if (message.role !== speaker) {
      speaker = message.role;
      blocks.push(`**${message.role === 'user' ? names.you : names.agent}**`);
    }
    blocks.push(text);
  }
  return `${blocks.join('\n\n')}\n`;
}
