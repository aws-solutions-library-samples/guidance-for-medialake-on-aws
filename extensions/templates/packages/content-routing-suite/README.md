# Content Routing Suite

Routing labels for every ingested video: the **Content Routing Pipeline** and the governed
`analysis.content-routing` namespace (**Content Routing** schema) it writes into, the two
Prompt Service prompts the labelling steps use, and the **Analysis Audio Pipeline**, which makes
the WAV routing transcribes from. Import the package to start labelling new videos as soon as
their filmstrip and analysis WAV exist; the import asks for nothing. See the pipeline's README
for how the first pass and the second tier work and what they cost.

A video with no audio track gets no analysis WAV and is not routed. Downstream pipelines chain
on the labels with a `metadata-trigger` (see the pipeline README).
