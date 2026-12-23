# Entity Web Classification
Classifies the names found in a news programme as a person, an organisation or a brand, from the web search results supplied for each name, and returns the spelling those results agree on.

It is driven by the `classify-entities-web` node, which groups the spellings of each
name, calls Amazon Bedrock AgentCore Web Search once per group and sends the candidates to this
prompt in batches of at most ten. The node, not the prompt, decides what is applied.

## Verdicts

- `person`: a human.
- `organization`: a company, institution, government body, party, team, broadcaster or other
  named body. A company that also sells under its own name is an organisation.
- `brand`: a product or consumer brand name rather than the body that owns it.
- `ambiguous`: the results are about different entities.
- `not_found`: no result is about the name.

Each verdict carries a `canonical_name`, an `org_type` from a closed vocabulary (`none` for a
person or a non-answer), a self-reported `confidence`, the `source_urls` that support it, a
short `reason`, `same_subject` (every cited URL is about the one entity the verdict
describes) and `excluded_results` (the result numbers about a different same-name entity).

## Rules the model is held to

- The verdict comes from the supplied results; background knowledge is used only to read them.
- `source_urls` are copied from the supplied results. The node drops any URL that is not in
  that candidate's results, and keeps the name unchanged when no supplied URL is left.
- Only results about the verdict's subject are cited. When same-name results do not say
  which entity is meant, the answer is `ambiguous`. A result may carry no text.
- Roles and affiliations are context only and are never changed.

The node also refuses a verdict whose confidence is under its threshold and a rename too far
from every spelling of the group, so the model's answer is one of several checks, never the
only one.

## Variable

- `candidates` (text): a JSON array of candidates, each with an id (`c1`, `c2`…), the name,
  its alternate spellings, the slots it was found in (which may include `organization`, a
  company or brand named in speech), its role and affiliation when known, and
  the numbered search results (title, URL, publication date, an extract of at most 600
  characters). The node supplies it itself, so a pipeline maps no row for it.

## Output

The prompt declares no output schema: the verdict schema is written into the system turn, and the
answer arrives as text (`output.messages[0].content`), not as `output.object`. Under a
contract, Claude 5.x on Bedrock either decoded the verdict keys in alphabetical order, which
produced schema-valid placeholder verdicts with Claude Haiku 5.5, or received a trailing
system message that Bedrock refuses. The role segment asks for one JSON object and for each
verdict's fields in the order `id, verdict, canonical_name, …`. `classify-entities-web`
checks the text answer against the schema.

## Data handling

The result extracts reach the model only through this variable. The node never writes them to its
output, a log or an entity. An account that turns on Bedrock model-invocation logging would
log them with the rest of the request.

## Rendered shape

<!-- ir-shape:begin -->
Version 1.0.0, driven through `domain.renderer.render` by `tools/gen_shipped_prompt_ir.py` with placeholder values:

2 message(s), 3 text part(s), 0 media part(s), 1 cache boundary; ~1475 estimated tokens with placeholder values; no output schema.
- message 1 `system`: 1 text part(s), 5057 chars
- message 2 `user`: 2 text part(s), 838 chars; 1 cache boundary
<!-- ir-shape:end -->
