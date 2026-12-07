/**
 * Removing the agent's action markup from the text the user reads.
 *
 * The agent emits proposals as control markup inside the same token stream as
 * its prose — `<response_action>…</response_action>`, or one of several legacy
 * JSON envelopes. Those become ResponseActionCards, so the raw form must never
 * reach the bubble.
 *
 * Stripping only COMPLETE blocks is not enough, and that was the visible bug: a
 * block arrives over several deltas, so until its closing tag lands there is
 * nothing for a complete-block pattern to match and the half-written markup
 * renders as prose, then disappears when the tag finally closes. The user sees a
 * burst of JSON flash past on every action.
 *
 * So there are two passes: complete blocks anywhere in the text, then a trailing
 * block that is still being written.
 *
 * The second pass is where false positives would hurt — it truncates to the end
 * of the text, and the same function renders the FINAL message, so an
 * over-eager rule would permanently swallow real content rather than briefly
 * hide it. It is therefore restricted to markup that cannot be prose:
 * `<response_action>` is a control token the agent never writes conversationally,
 * and a JSON envelope is only cut while its braces are still unbalanced — an
 * agent explaining a complete `{"response": …}` shape in an answer is balanced,
 * so it survives.
 */

/**
 * Complete action blocks, in the order ChatPanel has historically removed them.
 *
 * Ordering matters for the envelope patterns: the outer `{"response": {…
 * "actions": […]}}` form has to go before the bare `{"actions": […]}` inside it,
 * or the inner match leaves a dangling `{"response": {}}` fragment behind.
 */
const COMPLETE_BLOCK_PATTERNS: readonly RegExp[] = [
  // Full response envelope: {"response": {"message": "...", "actions": [...]}}
  /\{\s*"response"\s*:\s*\{[\s\S]*?"actions"\s*:\s*\[[\s\S]*?\]\s*\}\s*\}/g,
  // Standalone {"actions": [...]}
  /\{\s*"actions"\s*:\s*\[[\s\S]*?\]\s*\}/g,
  // {"action": "propose_workflow", ...}
  /\{\s*"action"\s*:\s*"propose_workflow"[\s\S]*?\n\s*\}/g,
  // A fenced block carrying a create_workflow action
  /```[\s\S]*?\{[\s\S]*?"(?:action_type|type)"\s*:\s*"create_workflow"[\s\S]*?\}[\s\S]*?```/g,
  // Loose workflow descriptors the agent emits alongside the above
  /\{\s*"(?:workflow_name|trigger_type)"[\s\S]*?\}/g,
  // XML form — the one the system prompt actually instructs
  /<response_action>[\s\S]*?<\/response_action>/g,
];

/** The XML control token, cut on sight when it has no closing tag. */
const XML_OPEN = '<response_action>';

/**
 * Canonical openings used for the "still arriving" checks.
 *
 * Only these three: they are the openings that identify an envelope on their own.
 * `{"action":` is deliberately absent — it prefixes `propose_workflow` but also
 * any number of things the agent might legitimately show in an answer, and this
 * pass truncates rather than excises.
 */
const STREAMING_SENTINELS: readonly string[] = [XML_OPEN, '{"actions":', '{"response":'];

/** Shortest sentinel prefix worth cutting; a lone `<` or `{` is left alone. */
const MIN_PARTIAL_SENTINEL = 2;

/** True when *fragment* opens more objects than it closes. */
function hasUnbalancedBraces(fragment: string): boolean {
  let depth = 0;
  for (const char of fragment) {
    if (char === '{') depth += 1;
    else if (char === '}') depth -= 1;
  }
  return depth > 0;
}

/**
 * Cut a trailing action block that has not finished arriving.
 *
 * Runs only after complete blocks are gone, so a remaining opening really is
 * unterminated rather than one this pass failed to pair up.
 */
function removeStreamingRemnant(text: string): string {
  // The XML token cannot be prose: an unclosed one is always mid-stream.
  const xmlAt = text.lastIndexOf(XML_OPEN);
  if (xmlAt !== -1) return text.slice(0, xmlAt);

  // A JSON envelope, but only while it is structurally incomplete.
  for (const pattern of [/\{\s*"response"\s*:/g, /\{\s*"actions"\s*:/g]) {
    let match: RegExpExecArray | null;
    let openAt = -1;
    while ((match = pattern.exec(text)) !== null) openAt = match.index;
    if (openAt !== -1 && hasUnbalancedBraces(text.slice(openAt))) {
      return text.slice(0, openAt);
    }
  }

  // The sentinel itself may be only partly delivered (`<respons`, `{"acti`).
  for (const sentinel of STREAMING_SENTINELS) {
    for (let length = sentinel.length - 1; length >= MIN_PARTIAL_SENTINEL; length -= 1) {
      if (text.endsWith(sentinel.slice(0, length))) {
        return text.slice(0, text.length - length);
      }
    }
  }

  return text;
}

/**
 * The message text with every trace of action markup removed — complete blocks
 * and any block still streaming.
 *
 * Collapses the blank runs the removals leave behind so a stripped message does
 * not render as a tall empty bubble.
 */
export function stripActionMarkup(text: string): string {
  if (!text) return '';

  let result = text;
  for (const pattern of COMPLETE_BLOCK_PATTERNS) {
    result = result.replace(pattern, '');
  }
  result = removeStreamingRemnant(result);

  return result.replace(/\n{3,}/g, '\n\n').trim();
}
