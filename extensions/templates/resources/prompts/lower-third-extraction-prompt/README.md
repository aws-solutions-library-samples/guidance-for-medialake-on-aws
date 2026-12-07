# Lower Third Extraction

Reads a single video frame and reports only the text PRINTED on it, separating programme branding and headline banners from a person's name card (lower third). Never infers an unprinted name.

Rule 4 covers joint captions: a caption naming two or more people at once, such as an opening card listing both presenters, reports exactly one person in `name` (the first printed) and keeps the others in `verbatimText`. merge-onscreen-names splits a joint name independently of the model.
