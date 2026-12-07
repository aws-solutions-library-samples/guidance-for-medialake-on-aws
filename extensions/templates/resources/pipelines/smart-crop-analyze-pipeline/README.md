# Smart Crop Analyze

Run it from the Asset Bin, or from Reframe mode on a video, on a video or a moment of one. It
asks Elemental Inference where the region of interest is and saves a **draft** crop plan for
each selected ratio: one span per shot (when the video has shots), each with the box of that
ratio centred on the subject. Open the video's Reframe mode to review the drafts, move or resize
any box, approve, and render with Social Reframe.

The vertical and square presets only (9:16, 4:5, 3:4, 1:1, 2:3), because that is what
Elemental Inference smart crop supports; draft a custom ratio in Reframe mode. Ranges up to 10 minutes per
run; analyse a moment of a longer video. Available where MediaConvert Smart features are:
us-east-1, us-west-2, eu-west-1, ap-south-1, ap-southeast-2.
