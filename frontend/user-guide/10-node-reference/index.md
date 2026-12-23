# Node reference

Every node you can place on the canvas, grouped by category. Each page is generated from the node's manifest and release records.

## Asset operations

| Node | What it does |
|---|---|
| [Add Asset Comment](add-asset-comment.md) | Posts a comment on each asset or picked representation as the pipeline. |
| [Build Asset Relationship](build-asset-relationship.md) | Links the pipeline's asset to another asset or to a canonical entity. The link carries this pipeline run, so Activity on the entity shows the run and step that made it. |
| [Derived Source Attach](derived-source-attach.md) | Registers a covered derived asset's own TAMS Source as its one rendition, so it plays from its own Source. |
| [Derived Source Purge](derived-source-purge.md) | Deletes a purged TAMS derived asset's own store Source and Flows, only those this deployment tagged for that asset. |
| [Derived Source Write](derived-source-write.md) | Gives each derived asset with write-back its own TAMS Source and Flows and registers its range's segments by reference, in batches. |
| [Ensure Analysis Representation](ensure-analysis-representation.md) | Decides whether a speech-analysis derivative (16 kHz mono PCM, purpose analysis/speech) already exists for this asset, so a pipeline can skip re-reading the master. The derivative is… |
| [Find Assets](find-assets.md) | Looks assets up by checksum, storage location or identifier. |
| [Get Asset](get-asset.md) | Reads assets and passes their details to the next step. |
| [Live Source Availability](live-source-availability.md) | Writes where a TAMS source's stored media now starts onto its timeline and onto the derived assets that lost media. |
| [Live Source Timeline](live-source-timeline.md) | Writes a TAMS media event onto the source asset's timeline, mints and times the derived assets the head moved through, and passes on a closed write-back range left without its own store Source. |
| [Place Asset Hold](place-asset-hold.md) | Places a retention or investigation hold on assets. |
| [Presign URL](presign-url.md) | Mints a short-lived, anonymously fetchable HTTPS URL for one of an asset's representations, so a downstream step can hand real bytes to a consumer that has no Media Lake credentials — an external… |
| [Reclassify Asset](asset-reclassify.md) | Corrects an asset's closed mediaType after ingest by calling PATCH /v1/assets/{assetId}/classification. |
| [Register Renditions](register-renditions.md) | Copies the reframed renditions a MediaConvert completion reports into managed storage and registers each as a proxy/reframe representation of the asset, or as a new asset derived from it. |
| [Register Stem](stem-register.md) | Copies one separation stem into the managed Derived plane and registers it as a derived representation (audio-intelligence B3). |
| [Remove Asset Relationship](remove-asset-relationship.md) | Removes relationship edges between assets. |
| [Representation Register](representation-register.md) | Registers or reclassifies representations and can emit independent bounded embedded metadata for the exact version after create, reaffirm, or supersede. |
| [Request Download](request-download.md) | Requests a zipped download for the run starter. |
| [Retrieve Offline Media](retrieve-offline-media.md) | Brings one offline file back and waits until it reads. |
| [S3 Copy](s3-copy.md) | Copies an upstream S3 object — or, in prefix mode, every object under an S3 prefix (e.g. a frame sequence plus its WebVTT scrub index) — into the managed Derived bucket and emits ready-to-register… |
| [Search Assets](search-assets.md) | Runs a Media Lake search and passes the hits to the next step. |
| [Set Asset State](set-asset-state.md) | Archives, trashes or restores assets, or removes representations. |
| [Set Share Link](set-share-link.md) | Creates, reuses or revokes share links on assets as the pipeline. |
| [Set Storage Tier](set-storage-tier.md) | Moves picked files to a storage tier or S3 class. |
| [Source Renditions Refresh](source-renditions-refresh.md) | Reads a watched TAMS Source whole and writes its renditions on the source asset; a read that is not complete writes nothing. |
| [Start Connector Sync](start-connector-sync.md) | Starts a sync of a connector, or of one source, and reports whether it started. |
| [Store Embeddings](store-embeddings.md) | Writes embedding vectors to the tenant's vector indexes through the vector route layer, routing each embedding family to its own index. |
| [Transcript Slice Append](transcript-slice-append.md) | Adds one chunk's transcript cues to a transcript lane that grows while the video uploads, keeping the slices other chunks already published. |
| [Update Asset Metadata](update-asset-metadata.md) | Writes governed metadata at one of three grains, chosen with the 'grain' selector. |
| [Vocal Activity Regions](vocal-activity-regions.md) | Derives transcription spans from where the singing actually is, by reading frame energy on the separated vocal stem's 16 kHz mono ASR derivative. |

## Collections

| Node | What it does |
|---|---|
| [Add Collection Items](add-collection-items.md) | Adds assets, asset segments or entities to a collection. Each is added, skipped or failed on its own. |
| [Create Collection](create-collection.md) | Creates a collection, with an optional parent, type and metadata. |
| [Delete Collection](delete-collection.md) | Soft-deletes a collection. It can be recovered until its retention runs out. |
| [Get Collection](get-collection.md) | Reads one collection: its name, description, type, owner, metadata, item count and version. |
| [List Collection Items](list-collection-items.md) | Lists a collection's assets, segments and entities in the collection's order. |
| [List Collections](list-collections.md) | Lists the collections the pipeline can read, filtered by parent, type, owner or name. |
| [Remove Collection Items](remove-collection-items.md) | Removes items from a collection by reference key, asset id or reference. The assets themselves are untouched. |
| [Update Collection](update-collection.md) | Changes a collection's name, description or metadata: merge fields, replace them all, or remove some. |
| [Update Collection Item](update-collection-item.md) | Moves an item within a collection, or gives a segment item a new range. |

## Content analysis

| Node | What it does |
|---|---|
| [Agent Task](agent-task.md) | Execute an AI agent task — the agent evaluates content, produces structured output or verdicts, and returns results downstream. Supports Prompts Service integration or inline instructions. |
| [Align Script to Cut](script-align.md) | Places a screenplay's scenes on a cut from their dialogue — and, with a picture pass, the scenes dialogue cannot — snaps to shot cuts, and stages structure.scenes rows naming each narrative scene. |
| [Align Words](align-words.md) | Collects a finished wav2vec2 forced-alignment job and emits the timed WORD LIST the sentence splitter consumes. Pair it with Submit Word Alignment across a Wait For Async Job step. |
| [Align Words (Collect Windows)](align-window-collect.md) | Gathers every batch's finished forced alignment after a map-items fan-out of Submit Alignment Window and emits the timed word list the sentence splitter reads, with Align Words' outputs. |
| [Analyze Image](analyze-image.md) | Sends an image to a multimodal (vision) model with a prompt compiled by the Prompt Service to extract topics, summarize, describe, classify, or caption. |
| [Analyze Shot Window](analyze-shot-window.md) | Reads one window of consecutive shots with a vision model and returns one document per shot, including whether it opens a new scene. More frames than the prompt declares is refused, not truncated. |
| [Analyze Song Structure (submit)](structure-analyze-submit.md) | Submits a song-structure analysis job to the Models Service asynchronously and emits a job handle for Wait For Async Job (audio-intelligence B4). |
| [Analyze Text](analyze-text.md) | Analyzes text content (summarize, classify, extract, translate, sentiment) by invoking a model via the Models Service with a prompt compiled by the Prompt Service. |
| [Analyze Video](analyze-video.md) | Analyzes an asset video with TwelveLabs Pegasus 1.5 (on Amazon Bedrock or TwelveLabs) via the Models Service and a Prompt Service prompt, returning time-coded segments. |
| [Assemble Scenes](assemble-scenes.md) | Folds the shot-window fan-out into a structure.scenes lane: groups shots on the model's flags, absorbs a few spurious boundaries, votes scene attributes and joins people by time. |
| [Assign Hour Faces](assign-hour-faces.md) | Assigns a live hour's faces: who is on screen and which face is evidence for each hour speaker. Writes the appearances.people lane and seals the hour's faces at close. |
| [Assign Hour Speakers](assign-hour-speakers.md) | Gives a live hour's window-local speakers one id per voice across the hour, resolves them to tenant-wide global speakers when voiceprints are persistent, and writes its speaker-turns lane by range. |
| [Audio Analysis (collect)](audio-analysis-collect.md) | Reads a finished diarization, music detection, music identification or lyric job and writes its timeline rows as a run artifact for Update Asset Metadata. |
| [Audio Analysis (submit)](audio-analysis-submit.md) | Submits a speaker diarization, music detection, music identification, lyric transcription or lyric alignment job to the Models Service and hands back a job handle. |
| [Bind Identities To Lane Rows](appearance-identify.md) | Puts the resolved personId onto lane rows, producing the artifact the lane is actually written from. |
| [Build Transcription & Diarization Output](build-diarization-output.md) | Builds sentence-level JSON/WebVTT, managed text descriptors, and actual consecutive-speaker timeline turns with measured ASR confidence. |
| [Cluster Speakers](cluster-speakers.md) | Global speaker clustering over per-SENTENCE voiceprints. |
| [Collect Lyrics](lyrics-collect.md) | Reads a finished asynchronous lyrics transcription and emits timestamped cues (audio-intelligence B5). The second half of the chain Submit Lyrics Transcription, Wait For Async Job, Collect Lyrics. |
| [Collect Song Structure](structure-collect.md) | Reads a completed song-structure job after Wait For Async Job resumes the execution and emits three things (audio-intelligence B4): section_items, OTIO timeline segments ready for Update Asset… |
| [Collect Speech Transcription](transcribe-speech.md) | Reads a finished speech transcription job and emits the transcript that Align Words and Split Sentences consume. |
| [Collect Voiceprints](voice-embed.md) | Reads a finished voiceprint job and returns one 256-d WeSpeaker vector per utterance, plus every utterance that could not be embedded and why. |
| [Content Routing Classify](content-routing-classify.md) | Labels a video's content type, programme form and production stage with Nova 2 Lite; first pass on 16 frames, second tier on 32-frame contact sheets plus audio. |
| [Content Routing Evidence](content-routing-evidence.md) | Chooses up to 16 frames across a video's filmstrip with quality gates (black, flat, blur, duplicate) and emits them with technical facts and audio regions for content routing. |
| [Detect Objects](detect-objects.md) | Finds objects or labels in asset images with a platform vision model. |
| [Diarize Segments](diarize-segment.md) | Reads a finished speaker-segmentation job and emits two timelines: speech and overlap. Pair it with Submit Speaker Segmentation across a Wait For Async Job step. |
| [Face Cluster](face-cluster.md) | Groups tracks that are the same person and emits cluster ids that are STABLE within the run. |
| [Face Detect](face-detect.md) | Detects faces across one window of frames, packing them into a single grid so DetectFaces is billed once per window instead of once per frame — 3,600 sampled frames per content hour become about 120… |
| [Face Name](face-name.md) | Runs a RecognizeCelebrities plurality vote over each cluster's best frames and emits the lane-ready appearance rows; also marks named faces shown on a screen. |
| [Face Plan](face-plan.md) | Builds the frame manifest and the probe plan for the native face pipeline. |
| [Face Suggest](face-suggest.md) | Asks the Entity Service who each face cluster is. Match exclusions (keep-distinct decisions) are only added or lifted by reviewers and administrators; this node reads them and never writes them. |
| [Face Track](face-track.md) | Turns per-window detections into tracks: one person's continuous presence within one shot. |
| [Face Window Detect](face-window-detect.md) | Detects, tracks and clusters a live hour's newly covered faces frames, window by window, into hour faces F{n} through the hour's registered transient collection; passes its input through. |
| [Frame Extract Plan](frame-extract-plan.md) | Splits a video into extraction windows for a 'map-items' fan-out over 'extract-frames', which is what removes the ~2-hour ceiling a single invocation has. |
| [Generate Embeddings](generate-embeddings.md) | Turns an asset into vectors for semantic search. |
| [Guard Partition Output](guard-partition-output.md) | Checks a model's transcript partition, retries a placeholder, failed or stuck job, and fails when retries run out, keeping a real low-coverage answer as the last resort. |
| [Link Speakers By Voiceprint](link-speakers-by-voiceprint.md) | Resolves speakers that overlap co-occurrence left unlinked across windows by voiceprint (WeSpeaker via the Models Service), writing a new relinked speech-transcript document. |
| [Load Output](load-output.md) | Fetches a timed document a prior stage produced (currently JSON) and normalizes it twice from one read: into prompt-ready cues for an LLM node (analyze-text / generate-text), and into a write-ready… |
| [Match Voices](voice-index-match.md) | Asks the speaker voiceprint index who each of this asset's speakers is, among the voices already indexed, and returns PROPOSALS with their evidence — not links. |
| [Normalize Partition](normalize-partition.md) | Turns a claimed partition into an actual one, deterministically. |
| [Plan Alignment Windows](align-window-plan.md) | Plans a transcript's word alignment into bounded batches of spans and emits them as 'items' for a Map Items fan-out, so no single alignment job covers a whole long programme. |
| [Plan Shot Windows](shot-window-plan.md) | Packs a shot lane into image-bounded windows for scene-boundary reading, each with its context shot, its frames addressed against the piecewise ordinal grid and its own slice of the transcript. |
| [Prepare Voice Index Write](voice-index-write.md) | Shapes labelled sentence voiceprints into the envelope Store Embeddings consumes, so they land in the speaker voiceprint index through the route layer. |
| [Read Lower Thirds](read-lower-thirds.md) | Reads on-screen name cards from extracted frames, one frame at a time, via a vision model — and keeps each reading joined to the speaker_id the frame was grabbed for. |
| [Reconcile Live Partition](reconcile-live-partition.md) | Folds a live hour's tail partition into interview, link, voice and lane actions, assigns parts to stories, and decides who each hour speaker is by one precedence. |
| [Segment Image](segment-image.md) | Finds and masks objects with a Segment Anything model, on an image or on frames sampled from a video, and outputs each instance's score, box and mask. |
| [Segment VAD Chunk](segment-window.md) | Runs speaker segmentation (VAD) over ONE fixed chunk of a long asset — submits its own async Models job and polls for it, so N chunks run concurrently as N Map iterations and the pipeline pays the… |
| [Separate Stems (submit)](separate-stems-submit.md) | Submits an audio source-separation job to the Models Service and hands back a job handle for a downstream Wait For Async Job step. |
| [Separation Collect](separation-collect.md) | Reads a finished source-separation job and turns its result manifest into per-region, per-stem copy/register instructions plus the vocal-stem list the lyrics path transcribes. |
| [Shot Detect](shot-detect.md) | Folds the embedding fan-out into the video.shots lane (PersonaIdentity). |
| [Shot Embed](shot-embed.md) | Embeds one batch of coarse frames through the Models Service (PersonaIdentity §4.1, §11.3). |
| [Shot Plan](shot-plan.md) | Builds the coarse embedding grid and the embed batches for native shot detection (PersonaIdentity §4.1). |
| [Split Sentences](split-sentences.md) | Reads a finished SaT job and turns its character spans into TIMED sentences — the unit everything downstream works in: one voiceprint per sentence, one speaker label per sentence, one row per… |
| [Stitch Diarized Windows](stitch-diarized-windows.md) | Collects every MOSS window after a map-items fan-out, de-duplicates overlapping seams, links speaker labels across windows by overlap co-occurrence, and writes one asset-wide transcript. |
| [Submit Alignment Window](align-window-submit.md) | Submits ONE planned alignment batch as an async wav2vec2 forced-alignment job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it. |
| [Submit Lyrics Transcription](lyrics-transcribe-submit.md) | Queues an asynchronous lyrics transcription and returns a job handle for Wait For Async Job to park on (audio-intelligence B5). |
| [Submit Sentence Split](split-sentences-submit.md) | Joins the ASR word list into one string and submits it to SaT (segment-any-text) for sentence segmentation, handing a job handle to a Wait For Async Job step. Pair it with Split Sentences. |
| [Submit Speaker Segmentation](diarize-segment-submit.md) | Submits one audio chunk to pyannote segmentation-3.0 and hands a job handle to a Wait For Async Job step. |
| [Submit Speech Transcription](transcribe-speech-submit.md) | Queues an asynchronous SPEECH transcription and returns a job handle for Wait For Async Job to park on. |
| [Submit Voiceprints](voice-embed-submit.md) | Submits one batch of utterances to WeSpeaker ResNet34-LM for 256-d voiceprinting and hands a job handle to a Wait For Async Job step. Pair it with Collect Voiceprints. |
| [Submit Word Alignment](align-words-submit.md) | Submits a transcript and the audio it was transcribed from to wav2vec2 CTC forced alignment, handing a job handle to a Wait For Async Job step. Pair it with Align Words. |
| [Summarize Interview Segments](summarize-interview-segments.md) | Writes a prose description of each interview a whole-asset partition found, and one sentence on each named participant, so the interview and its people are created with real descriptions. |
| [Summarize Live Interview](summarize-live-interview.md) | Writes the description of each live interview that becomes final and the summary of each live story that gains a part or goes final, and proposes possibly-same-story links. |
| [Transcribe (Collect)](transcribe-collect.md) | Reads a transcript from a speech-to-text job that has ALREADY finished, and emits it as node outputs — the full text, OpenTimelineIO-timed cues ready for a timeline write, and an asset-whole summary… |
| [Transcribe Audio](transcribe-audio.md) | Turns speech into a timed transcript and emits it as node outputs — the full text, OpenTimelineIO-timed cues ready for a timeline write, and an asset-whole summary block. |
| [Transcribe Lyrics](lyrics-transcribe.md) | Transcribes sung lyrics from an asset's music regions and emits timestamped cues (audio-intelligence B5). |
| [Transcribe Submit](transcribe-submit.md) | Starts an asynchronous speech-to-text job and hands back a job handle, without waiting for it. |
| [Transcribe Window (Submit & Wait)](transcribe-window-submit.md) | Submits ONE planned window's transcription as an async Models job and parks the Map iteration on a Step Functions task token until the job's completion event resumes it. |
| [Transcribe Windows](transcribe-window.md) | Transcribes a long asset window by window — one async Models job per window, all submitted before any is awaited, so they decode concurrently and the pipeline pays the SLOWEST window rather than the… |
| [Transcribe Windows (Collect)](transcribe-window-collect.md) | Gathers every window's finished transcription after a map-items fan-out of transcribe-window-submit: reads each chunk's job id off the map manifest, fetches the completed job from the Models… |
| [Validate Hour](validate-hour.md) | Report-only check of a live hour analysed window by window against a whole-hour reference, including the hour's face checks; writes the diff. |
| [Vector Search](vector-search.md) | Finds the nearest indexed items to a vector through a vector route. |
| [Voiceprint Utterances (Batched)](voice-embed-batches.md) | Voiceprints every utterance of an asset across as many requests as the model will take. |

## Content generation

| Node | What it does |
|---|---|
| [Generate Audio](generate-audio.md) | Makes audio from a prompt with a Models Service model, under a per-run cap. |
| [Generate Text](generate-text.md) | Generates text (write, rewrite, draft, template) from a prompt or structured input by invoking a model via the Models Service with a prompt compiled by the Prompt Service. |
| [Generate Video](generate-video.md) | Makes video from a prompt with a Models Service model, under a per-run cap. |
| [Image Generation](image-generation.md) | Generate an image from a prompt through the Models Service, or edit a source image (image-to-image) on a model that takes one. |

## Data transformation

| Node | What it does |
|---|---|
| [Build Clip List](build-clip-list.md) | Turns assets and asset segments (a collection's items, a lane's rows, or a list) into an ordered clip list: each clip's name, source range, reel, file and start timecode, laid end to end. |
| [Dedupe Items](dedupe-items.md) | Keeps one entry per identity in a list: matches items on the first key field with a value, merges their fields by rule and maps every input item to its entry. |
| [Export Segment Transcript](export-segment-transcript.md) | Writes an asset's transcript segment lane as the rich JSON transcript (sentences with start, end, speaker_id, text and confidence) that Load Output reads, and outputs its s3:// uri. |
| [List Operations](list-ops.md) | Filters, sorts, limits, de-duplicates, flattens or groups a list and emits it as 'items', the list Map Items reads by default. |
| [Parse Screenplay](screenplay-parse.md) | Reads a Fountain or Final Draft screenplay and writes its narrative graph (scenes, characters, story places and their links) through the OMC import; stages the dialogue for script-align. |
| [Pipeline Usage Tracking](pipeline-usage-tracking.md) | Prices the current pipeline execution per Step Functions state. |
| [Plan Time Windows](plan-time-windows.md) | Splits a long timeline into bounded windows and emits them as 'items', the list the Map Items node fans out over. |
| [Read Edit Decision List](edl-parse.md) | Reads a CMX3600 EDL, finds each event's source asset by clip name, file name or reel, and makes the cut's DERIVED_FROM edges from that list exactly the sources it names. |
| [Transform](transform.md) | Builds a new payload from upstream outputs with one JSONata expression: rename, reshape, default, format, calculate, filter and map. |
| [Web Search](web-search.md) | Searches the web with AgentCore Web Search and returns citations per query (URL, title, date, domain), optionally with a model's answer. Never stores result text. |
| [Write Edit Decision List](write-edl.md) | Writes a clip list as a CMX3600 EDL: one cut per clip, laid end to end from the record start, with each source's clip name, file and reel. Saves the list under the run and outputs its location. |

## Entities

| Node | What it does |
|---|---|
| [Apply Identity Decision](identity-apply.md) | Turns a reviewer's identity decision into identity state. |
| [Assign Asset Faces](assign-asset-faces.md) | Assigns a VoD asset's faces through the tenant face-cluster registry: who is on screen, and face evidence for naming its speakers. Uncertain results become review items. |
| [Build Entity Relationship](build-entity-relationship.md) | Creates a typed entity-to-entity relationship through the Entity Service (POST /v1/entities/{sourceEntityId}/relationships). |
| [Classify Entities with Web Search](classify-entities-web.md) | Checks each named person and organisation in an analysis with AgentCore Web Search, then corrects its spelling and type and records the cited sources before entities are created. |
| [Collect Entities](collect-entities.md) | Find-or-creates every distinct entity a list of analysis items refers to, once, before any fan-out, and emits a lookup by external id and name; remembers resolutions when the pipeline keeps state. |
| [Create Entity](create-entity.md) | Creates a canonical entity, once per identity: a repeat create (retry, parallel Map item, another run) returns the existing entity. Reports whether each one resolved. |
| [Face Resolve](face-resolve.md) | The synchronous identity write path: match before minting, mint, classify, attach faces — one governed route call per step, chunked. |
| [Find & Match Entity](find-match-entity.md) | Finds an existing entity by external id or name. Exact mode matches exactly; scored mode scores fuzzy candidates and decides link, review or create. |
| [Get Entity](get-entity.md) | Reads entities by id, with metadata, links and key art when asked. |
| [Identify Speakers](speaker-identify.md) | Binds identities to diarized speakers using names lifted from the transcript. |
| [Materialize Entity Graph](materialize-entity-graph.md) | Turns one analysis item into an entity and its typed edges from a collect-entities lookup; applies a live hour's outbox actions; or reconciles a whole asset with a run's items. |
| [Merge On-Screen Names](merge-onscreen-names.md) | Joins the lower-third lane's per-frame name-card readings (analyze-image + the lower-third prompt) into the transcript analysis: aggregates one on-screen name per speaker turn and writes it… |
| [Remove Entity Relationship](remove-entity-relationship.md) | Deletes relationships of an entity, by id or by type and other end. |
| [Resolve Entities](resolve-entities.md) | Finds or creates every distinct entity a list of analysis items refers to, once per identity, before any fan-out; emits a lookup map and an outcome per entity. |
| [Resolve Entity Location](resolve-entity-location.md) | Looks up a location entity's name or address, and attaches the coordinates and address automatically when the provider's match is confident enough. |
| [Resolve Person Portrait](resolve-person-portrait.md) | Finds a reusably-licensed portrait for a person entity and sets it as their key art. |
| [Set Entity State](set-entity-state.md) | Archives, trashes or restores entities. Never purges. |
| [Update Entity Metadata](update-entity-metadata.md) | Writes validated, versioned metadata onto a canonical entity through the Entity scope owner (Epic 4). |

## Flow control

| Node | What it does |
|---|---|
| [Await Lane Coverage](await-lane-coverage.md) | Waits, bounded, until a segment lane of an asset reaches a target (the timeline's end, or an explicit target in ms), checking on an interval, then proceeds; or proceeds or fails at the limit. |
| [Conditional Branch](conditional-branch.md) | Evaluates an ordered list of conditional rules against the incoming data and routes the payload to the first matching output branch. |
| [Delay](delay.md) | Pauses the run for a number of seconds (1-900), or until a date and time that is fixed or comes from an earlier step. Compiles to native Step Functions states; no Lambda runs. |
| [Echo (Java)](echo-java.md) | Reference Java pipeline node on the java21 managed Lambda runtime. |
| [Echo (Rust)](echo-rs.md) | Reference Rust pipeline node (ZIP). |
| [Echo (Rust, full middleware)](echo-full-rs.md) | Reference Rust node using the FULL middleware decorator: reads input.json from the execution prefix, emits NodeRunStarted, runs the handler, writes output.json (node-IO envelope) + metadata.json,… |
| [Echo on Fargate (Rust)](echo-ecs-rs.md) | Reference Rust ECS Fargate node. |
| [External State Machine](external-sfn-step.md) | Invoke a Step Functions state machine in the tenant's own AWS account. Targets must be registered via the Integration Service; free-form ARN entry is prohibited. |
| [Fail Execution](fail-execution.md) | Stops the run as failed, with your error code and message. Compiles to a native Step Functions Fail state; place it on a branch, an outcome or a failure output. |
| [Fault Injector](fault-injector.md) | Permanent test node with a fixed, allowlisted failure repertoire: raise one of the six contract error classes, succeed on attempt N (retry-path testing), sleep-then-timeout, or long-sleep for abort… |
| [Generate Items](generate-items.md) | Deterministic test-item generation for exercising Map/Reduce and playback end-to-end. |
| [HTTP Request](http-request.md) | Calls an HTTPS API with an optional stored credential and returns its status, selected headers and body; a GET can follow pages. Routes 4xx or 5xx to Client or Server Error when Fail on Error is off. |
| [Invoke Pipeline](invoke-pipeline.md) | Invokes another managed pipeline as a child execution with lineage: one child and wait for it, one per item and continue, or one per item and wait for all. Failures propagate, aborts cascade. |
| [Live Hour Advance Prepare](live-hour-advance-prepare.md) | Classifies a live-hour run (window, completion, explicit start, stories-only or finalize sweep), creates the hour's state, then cuts the new stretch with the source's open stories. |
| [Map Items](map-items.md) | Chunk-first Map/Reduce over a collection (Inline mode). |
| [Publish Event per Item](fan-out-events.md) | Announces each item of a list as its own event, so another pipeline runs once per item. Does not wait: the run continues without knowing how the item pipelines end. |
| [Requeue Self](requeue-self.md) | Starts this same pipeline again once per item, from a scheduled run only, so a scheduled sweep can hand each piece of unfinished work to a normal run. |
| [Resolve Team Members](resolve-team-members.md) | Lists the members of one or more teams as user ids. |
| [Send Email](send-email.md) | Sends structured transactional email. Replaces free-text recipient lists with a structured array, adds HTML/plain-text switching, and supports attachments. |
| [Send Notification](send-notification.md) | Sends an in-app message to people and teams as the pipeline. |
| [Send Webhook](send-webhook.md) | Posts a JSON event to an HTTPS URL, optionally signed. |
| [State Once](state-once.md) | Continues on First the first time a run of a state group reaches it and on Duplicate every later time, so a pipeline does something once per group. |
| [Wait for Async Job](wait-for-async-job.md) | Pauses the pipeline (Step Functions .waitForTaskToken) until an external async job (e.g. a MediaConvert transcode) completes, then resumes downstream nodes with the completion result. |
| [Wait for Callback](wait-for-callback.md) | Sends a single-use callback URL to an HTTPS endpoint, then pauses the run until something POSTs to that URL. Resumes with the posted output, or routes to Timed Out when no callback arrives in time. |
| [Wait for Ingest](wait-for-ingest.md) | Pauses the run until the subject asset's upload has fully landed, then passes the upstream data through. Resumes at once if already complete; fails if the upload is aborted. |

## Media processing

| Node | What it does |
|---|---|
| [3D Model Proxy & Thumbnail (GLB)](model-proxy.md) | Loads a source 3D model (OBJ, glTF, GLB, PLY, STL, OFF) via trimesh and produces a normalized GLB (binary glTF 2.0) delivery proxy — the web-native format for <model-viewer>/three.js — plus a square… |
| [Append Window Filmstrip](append-window-filmstrip.md) | Captures a live window's frames at each configured size into the hour's managed still/filmstrip with a WebVTT scrub index, plus 7-day faces frames; the ocr crop is a setting. Seal re-registers. |
| [Audio Normalize (canonical WAV)](audio-normalize.md) | Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate… |
| [Audio Normalize (canonical WAV, Fargate)](audio-normalize-fargate.md) | Decodes the audio essence of any ffmpeg-decodable source (audio file, or the audio track of a video container) into a canonical PCM WAV analysis master — deterministic decode, explicit sample rate… |
| [Audio Proxy (ffmpeg)](audio-proxy.md) | Transcodes the audio essence of any ffmpeg-decodable source (WAV, FLAC, MP3, AIFF, OGG, WMA, M4A, and the audio track of any supported video container) into a standardized MP3 listening proxy —… |
| [Blend to GLB (Blender)](blend-to-glb.md) | Converts a Blender .blend scene to GLB (binary glTF 2.0) via headless Blender. |
| [Contact Sheet](contact-sheet.md) | Compose a list of frames into one or more JPEG proof sheets (a configurable grid, one tile per frame, an optional label per tile). Saves the sheets and returns their URIs. |
| [Document Preview & Thumbnail (PDF)](document-proxy.md) | Renders the first page of a source PDF via pdfium (pypdfium2) into a WebP preview (bounded by the max dimension) plus a square WebP thumbnail. |
| [Extract Frames](extract-frames.md) | Extracts a uniform frame grid from a video at a SUB-SECOND interval using ffmpeg, which the managed path cannot do: 'mediaconvert-submit.frame_interval_seconds' is an integer with a minimum of 1, so… |
| [Extract Image Metadata (libvips + OpenEXR + Pillow)](image-metadata.md) | Reads technical and descriptive metadata from image sources without decoding full pixel data. |
| [Extract Lower-Third Frames (ffmpeg)](extract-lower-third-frames.md) | Grabs targeted still frames from a source video with ffmpeg — several settled frames per speaker turn — cropped to the lower band where a broadcaster's name card (lower third) sits, for reading… |
| [Finalize Embedding Set](finalize-embedding-set.md) | Writes an EmbeddingSet's single readiness transition (Playback spec section 7.1) after a Map/Reduce embedding run. |
| [Generate Deep-Zoom Tiles](image-dzi-tiles.md) | Pre-computes a Deep-Zoom (DZI) tile pyramid from a large image master using Sharp/libvips dzsave: 256px WebP tiles at multiple zoom levels, so viewers stream full-resolution detail progressively… |
| [Generate WebVTT](generate-webvtt.md) | Generates a WebVTT track from pipeline artifacts. |
| [Image Proxy & Thumbnail (libvips + LibRaw + OpenEXR + Pillow)](image-proxy.md) | Decodes essentially any raster image and produces a standardized web-delivery proxy (WebP, bounded by the max dimension) plus an aspect-preserving thumbnail LADDER (WebP at 400 and 800 long-edge… |
| [MediaConvert Proxy Finalize](mediaconvert-proxy-finalize.md) | Validates MediaConvert transcoding outputs, extracts technical metadata, generates frame manifests, and emits the transcode output location for downstream copy + registration. |
| [MediaConvert Submit](mediaconvert-submit.md) | Submits a MediaConvert job from an outputs[] ladder (proxy videos, frame sequences, audio stems, reframed social renditions), returns a job handle, and finalizes the outputs on completion. |
| [Office to PDF (LibreOffice)](office-to-pdf.md) | Converts a source office document (DOC/DOCX, XLS/XLSX, PPT/PPTX, ODT/ODS/ODP, RTF, TXT, CSV) to PDF via headless LibreOffice. |
| [Parse & Validate Subtitles](subtitle-parse.md) | Parses a delivered subtitle/caption file (srt, vtt, ttml, itt, dfxp, sbv, lrc, scc, smi, ass, ssa, sub) into normalized cues with speakers preserved (WebVTT <v> voices, TTML/ITT ttm:agent, SSA Name,… |
| [Poster Frame](poster-frame.md) | Takes one frame from a video with ffmpeg and makes it an asset's poster (still/thumbnail), once per asset by default, under a stable representation id that new frames supersede. |
| [Prepare Video Embedding Segments](prepare-video-embedding-segments.md) | Plans time-range-native model input for long-form video embedding (Playback spec section 7). |
| [RED RAW Mezzanine (REDline, GPU)](red-raw-mezzanine.md) | Decodes a RED .R3D camera original with REDline on the AWS Batch GPU tier (CUDA) into an Apple ProRes mezzanine and reads its RED camera metadata. REDline is bring-your-own. |
| [Separate Speaker Channels](separate-speaker-channels.md) | Writes one audio file per diarized speaker — the SAME DURATION as the source, carrying that speaker's audio where they speak and silence everywhere else — plus a speaker_manifest.json side-car. |
| [Smart Crop Analyze](smart-crop-analyze.md) | Runs Elemental Inference smart crop on a video through one small MediaConvert job and returns draft crop plans per ratio for update-asset-metadata to propose to reframe.crop.<ratio>. |
| [Source Media Info](source-media-info.md) | Extracts technical media info (container, tracks, codecs, resolution, frame rate, duration, bit rate) from every file of the source representation with MediaInfo (WASM), including a partial upload. |
| [Split Video](split-video.md) | Cuts a video longer than a model can read (Pegasus on Bedrock: 2 h) into overlapping parts by stream copy, and passes a shorter one through as one part. |
| [Stage Media Range](stage-media-range.md) | Stages one range of an asset's media as an audio stem (AAC or 16 kHz WAV) and/or MP4 clip placed on its timeline: a live source's range through its connector's read route, a file's cut from the file. |
| [Streaming Transcode](streaming-transcode.md) | Encodes a video while its multipart upload is still arriving: MP4 analysis clips announced as each closes, then a full MP4 viewing proxy once the upload completes. |
| [Text Proxy & Thumbnail](text-proxy.md) | Publishes a plain-text source (txt, markdown, csv, html, xml, json, captions) as a viewable asset: copies the source bytes verbatim to the managed Derived bucket as the viewing proxy (only managed… |
| [Video Mezzanine (ProRes)](video-mezzanine.md) | Transcodes a video MediaConvert cannot read (FFV1, UT Video, MagicYUV, FFVHuff, Snow, ZMBV, ProRes in MKV) to an Apple ProRes .mov working copy with PCM audio. |

## Review

| Node | What it does |
|---|---|
| [Human Review](human-review.md) | Pauses the pipeline for a human review gate. |
| [Identity Review](identity-review.md) | Opens a TYPED identity.naming review for one candidate face cluster and pauses the workflow on its task token. |

## Third-party integration

| Node | What it does |
|---|---|
| [TMDB Lookup](tmdb-lookup.md) | Looks up a movie or TV show on The Movie Database (TMDB) by title/year and emits structured metadata (synopsis, genres, cast, artwork URLs) shaped for the update-asset-metadata node. |

## Triggers

| Node | What it does |
|---|---|
| [Agent Trigger](agent-trigger.md) | Allows the interface agent to launch this pipeline on an asset from chat. |
| [Asset Conditions Trigger](asset-conditions-trigger.md) | Starts the pipeline for an asset once EVERY declared condition on that asset is true — a representation registered (e.g. proxy/viewing) AND a metadata namespace at production (e.g.… |
| [Batch Settled Trigger](batch-settled-trigger.md) | Starts the pipeline once when every run of a batch (an Asset Bin action) has finished, on all its members, with everything those runs produced and the creator as the initiator. |
| [Connector Event Trigger](connector-event-trigger.md) | Triggers the pipeline on connector events: lifecycle, sync, object changes and the TAMS store events. An ordered trigger runs once at a time per watched source. |
| [Connector Ingest Trigger](connector-ingest-trigger.md) | Triggers the pipeline when a connector ingests an asset, or when a multipart upload's first part registers it and when that upload completes. Filter by connector, asset type, or sub-type. |
| [Manual Trigger](manual-trigger.md) | Starts the pipeline when a user runs it from the Asset Bin, on the selected assets, segments or entities, with the parameters the trigger form asks for. |
| [Metadata Trigger](metadata-trigger.md) | Starts the pipeline when an asset's governed metadata namespace reaches production with values that match — e.g. editorialDomain in [news]. Runs once per asset, or on change. |
| [Pipeline Event Trigger](pipeline-event-trigger.md) | Triggers the pipeline when another pipeline starts, completes, or fails execution. |
| [Representation Registered Trigger](representation-registered-trigger.md) | Triggers the pipeline when a representation of the selected type is registered on an asset by another workflow. |
| [Schedule Trigger](schedule-trigger.md) | Triggers a pipeline on a recurring schedule using EventBridge cron expressions. Adds custom trigger payload overrides and concurrent execution limits. |
| [Service Event Trigger](service-event-trigger.md) | Triggers the pipeline when Media Lake service events occur, such as asset updates, schema changes, or pipeline completions, or once per item another pipeline's Publish Event per Item step announces. |
| [Webhook Trigger](webhook-trigger.md) | Starts the pipeline when an external system calls this node's own webhook URL. Each node gets a unique endpoint with its own authentication. |

---

*Generated by `scripts/gen-node-reference.py` (`make gen-docs`).*
