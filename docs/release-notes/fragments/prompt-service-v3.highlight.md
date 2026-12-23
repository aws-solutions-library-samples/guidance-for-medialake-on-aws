### A prompt editor and playground built for pipelines

A prompt is now one body with typed variables (text, an image, a list of frames, a transcript,
a voice from a reference library) instead of a form of JSON fields. The editor highlights
variables, completes `{{` as you type, and shows the Output and Settings sections only for what
the prompt produces. A segmentation prompt has its own editor: definition cards, a field table
and reference images, and the same definitions run on a time-coded model by switching the time
source.

The playground runs a draft or any published version on an asset or a reference library, says
for each model whether the prompt works as written, works with adaptations or cannot run, shows
the estimated cost before an expensive run, and keeps recent runs for comparison. Publishing
computes the version bump from the change (a wording fix is a patch; a removed variable is a new
major), lists the pipelines bound to older majors, and lets you move labels such as `stable`.
Pipeline nodes bind to "Latest 1.x", a label or an exact version, and show an update badge when
a newer version fits.

Reference libraries (voice, character and style collections) are prepared once per provider
and go stale when their items change, and the chat assistant can apply or run a saved prompt on
an asset through `/prompt`.
