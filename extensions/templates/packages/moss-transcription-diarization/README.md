# MOSS Transcription & Diarization

Pipelines for the self-hosted **MOSS-Transcribe-Diarize 0.9B** model, served by the Models
Service on a SageMaker async GPU endpoint (`internal/moss-transcribe-diarize-0-9b`).

| Resource | What it does |
|---|---|
| `moss-transcription-diarization-pipeline` | Producer. Windowed transcription + diarization, published as managed `text/caption` and `text/transcript` representations, the `audio.speaker-turns` lane and `speech.diarization`. |
| `moss-transcription-diarization-eval-pipeline` | Evaluation. Same graph; writes documents under the execution prefix only. |

Prerequisite: the platform administrator installs the `moss-transcribe-diarize-0-9b` model
package after deploy (`POST /models/runtime/install`); the model is listed for pipelines once
its Deployment is ready. The package is not hydrated automatically for that reason.
