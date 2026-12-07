# Split Video

Cuts a video that is too long for a model into parts it can read, and passes a short one through untouched.

Amazon Bedrock refuses Pegasus on any file longer than two hours, whatever analysis window the request names: it measures the file. So a long recording has to be analysed as shorter files. At or under **Split above** (7,200 s) the video comes back as one part (the same object, offset 0, nothing copied). Longer, it is cut into the fewest equal parts of at most **Max part** (6,600 s), each but the first starting **Overlap** (60 s) early so anything across a cut is seen whole by one part.

Cuts are stream copies: no re-encode, so a part is exactly the source's pictures and sound and takes seconds to write. A stream copy starts on a keyframe, so each part starts at the keyframe at or before its planned start; `offsetSec` is that keyframe's time on the source. `keepFromSec` and `keepToSec` name the span each part is responsible for, so a consumer that merges the parts' results keeps each finding once.

Wire `output.parts` into Analyze Video's **Parts**. The parts are written under this node's run artifacts, which expire with the run's working data.
