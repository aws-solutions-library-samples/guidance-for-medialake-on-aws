# Segment Image

Finds and masks objects with a Segment Anything model from AI Models, through the Models
Service, and outputs what it found for **Update Asset Metadata**.

- **SAM 2** (for example `facebook/sam2.1-hiera-large`): with no prompt, every object in the
  frame; with **Boxes**, one object per box.
- **SAM 3** (`facebook/sam3`): every instance of each **Concept**, a short phrase such as
  `person` or `microphone`. Each concept is segmented separately and the result says which
  concepts were found.

## What it segments

- After **Extract Frames**, it samples **Frames** frames evenly from the grid and segments each.
- Otherwise it segments the asset's image: an image's viewing proxy or original, or a video's
  thumbnail.

## Output

`segmentation` holds the model, prompt, counts, the concepts found and, per frame, its time,
image URI and instances (score, box in source pixels, mask PNG URI and area). Typical wiring:

```
Manual Trigger → Extract Frames → Segment Image → Update Asset Metadata
                                                  (namespace segmentation.objects or
                                                   segmentation.concepts, sourcePath segmentation)
```

The step waits for its jobs, up to about 14 minutes, so a model whose endpoint is starting
from zero still finishes inside one step. Cost is the model's compute seconds.
