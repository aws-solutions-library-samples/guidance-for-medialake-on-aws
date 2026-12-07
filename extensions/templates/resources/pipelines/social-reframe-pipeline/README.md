# Social Reframe

Run it from the Asset Bin on one or many videos (or video segments). The launch form asks
which social aspect ratios to produce — 9:16 for Reels, Shorts, TikTok and Stories; 4:5 and
3:4 for portrait feeds; 1:1 square; 2:3 for Pinterest; 16:9 and 1.91:1 landscape — plus any
custom ratios typed as W:H (for example 5:7, 21:9), how to frame the picture
(center crop, letterbox, or Elemental Inference smart crop), and the
resolution (720, 1080, or match the source).

One run per selected asset or segment: media info, one MediaConvert job with one output per
ratio (a segment is clipped to its time window), then `register-renditions` copies each
rendition into managed storage and registers it as a `proxy/reframe` representation of the
asset — one deck per ratio in the asset's Files rail. The viewing proxy is untouched.

Smart crop needs a deployment in us-east-1, us-west-2, eu-west-1, ap-south-1 or
ap-southeast-2 and applies to vertical and square ratios only; the node refuses other
combinations before submitting. Pair with **Batch Download** to receive one zip of everything
a Bin action produced when its last run finishes.
