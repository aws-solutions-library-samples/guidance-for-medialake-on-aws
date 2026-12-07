# Content Routing

The asset-whole namespace `analysis.content-routing`, written once per run of the
**Content Routing Pipeline**.

| Field | Meaning |
|---|---|
| `routingStatus` | `routed` (first pass confident), `routed_escalated` (decided by the second tier), `uncertain` (still below the threshold after the second tier) |
| `editorialDomain` / `editorialDomainConfidence` | content type: scripted, factual, news, sports, music, advertising, education_training, corporate_internal, live_event_other, mixed, unknown |
| `programForm` / `programFormConfidence` | programme form: long_form, short_form, news_form, music_form, sports_form, promotional, supplementary, unknown |
| `productionStage` / `productionStageConfidence` | finished_program, work_in_progress, raw_footage, test_signal, unknown |
| `routingTier` | `first_pass` or `second_tier` |
| `routingModel`, `routingQuestionSet`, `routingPolicy` | what produced the label, so a re-run with a new version is distinguishable |
| `routingEvidence` | `s3://` URI of the evidence manifest (the frames chosen, and why others were rejected) |
| `routingAudioLanguage` | language detected in the sampled audio (second tier only) |

`music` covers every music performance, live or recorded; `live_event_other` is for live
events that are not primarily music or sport.
