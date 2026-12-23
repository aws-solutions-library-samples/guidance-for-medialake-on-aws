- **pipelines:** Resume (`POST /pipelines/executions/{id}/resume`) now re-runs the node that
  failed and the nodes after it, and keeps the results of the nodes that passed. Before, a
  resumed run restarted at the node's failure handler and failed again at once. A node's failure
  is no longer caught into a separate failed state, so a run now fails at the node itself.
  Redeploy each installed pipeline (`POST /pipelines/{id}/deploy`) to give it the new state
  machine; a run of a pipeline that was not redeployed answers `409` on Resume, and Re-run still
  works for it. Resume also answers `409` when the run ended in a failure output or a
  `fail-execution` node, and `404` when Step Functions no longer holds the run.
- **pipelines:** The Transcription and Diarization pipeline ends as a success, with a note and no
  speaker turns or captions, on a file with no speech, with too little speech to align, or with
  no voice to cluster. Before, such a file failed the run. Its steps now run one after another,
  so a run takes a little longer. Redeploy the installed pipeline to pick this up.
- **assets:** A segment lane with many large rows inside one time window is now stored. Before,
  a crowded window was refused once its rows passed the size of one stored item (seen on the
  people lane of a busy news clip). A single segment larger than one stored item is still refused
  with `422` `SEGMENT_CHUNK_TOO_LARGE`, and the message now says to make that segment smaller.
- **deploy:** The teardown tool (`cicd/medialake-cleanup.yaml`) now removes the environment's
  EventBridge V2 bus, can delete the deployer stack on the first try, and deletes the API stack
  after the service stacks that use its authorizer. Before, a destroy could leave the bus
  behind, and the next deploy of the same environment failed with "Resource already exists".
  Update the cleanup stack from the new template before the next destroy.
